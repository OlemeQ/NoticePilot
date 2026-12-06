"""Shared KNU source transport and network-security primitives."""

from __future__ import annotations

import gzip
import http.client
import ipaddress
import re
import socket
import ssl
import time
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING, Any
from urllib import robotparser
from urllib.parse import parse_qs, urljoin, urlparse

if TYPE_CHECKING:
    from knu_incremental_scanner import RequestBudget


USER_AGENT = "NoticePilotBot/0.1 (+https://github.com/example/noticepilot)"
ALLOWED_HOSTS = frozenset({"kangwon.ac.kr", "www.kangwon.ac.kr"})
ALLOWED_PATHS = {
    "robots": "/robots.txt",
    "list": "/ko/bbs/720/list.do",
    "detail": "/ko/bbs/720/detail.do",
}
MAX_BODY_BYTES = 2 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 15
MIN_REQUEST_INTERVAL_SECONDS = 1
TRANSIENT_STATUS_CODES = frozenset({429, 502, 503, 504})
MAX_ATTEMPTS = 3
MAX_REDIRECTS = 3
MAX_HTTP_REQUESTS = MAX_ATTEMPTS + MAX_REDIRECTS


class IngestionError(Exception):
    """An intentionally non-diagnostic error safe to surface to operators."""

    def __init__(self, code: str, *, transient: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.transient = transient


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


def decode_html(body: bytes, content_type: str) -> str:
    charset = ""
    for parameter in content_type.split(";")[1:]:
        key, separator, value = parameter.strip().partition("=")
        if separator and key.lower() == "charset":
            charset = value.strip('"\'')
            break
    for encoding in (charset, "utf-8", "cp949", "euc-kr"):
        if not encoding:
            continue
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    raise IngestionError("response_decode_failed")


def _decompress_limited(body: bytes, content_encoding: str) -> bytes:
    encoding = content_encoding.strip().lower()
    try:
        if not encoding or encoding == "identity":
            result = body
        elif encoding == "gzip":
            with gzip.GzipFile(fileobj=BytesIO(body)) as stream:
                result = stream.read(MAX_BODY_BYTES + 1)
        elif encoding == "deflate":
            decompressor = zlib.decompressobj()
            result = decompressor.decompress(body, MAX_BODY_BYTES + 1)
            if len(result) <= MAX_BODY_BYTES:
                result += decompressor.flush(MAX_BODY_BYTES + 1 - len(result))
        else:
            raise IngestionError("response_encoding_invalid")
    except (OSError, zlib.error) as error:
        raise IngestionError("response_decode_failed") from error
    if len(result) > MAX_BODY_BYTES:
        raise IngestionError("response_too_large")
    return result


def _public_addresses(
    hostname: str,
    resolver: Callable[[str], list[str]],
) -> list[str]:
    try:
        values = resolver(hostname)
    except OSError as error:
        raise IngestionError("dns_resolution_failed", transient=True) from error
    if not values:
        raise IngestionError("dns_resolution_failed", transient=True)
    addresses: list[str] = []
    for value in values:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as error:
            raise IngestionError("dns_address_invalid") from error
        if not address.is_global:
            raise IngestionError("dns_address_blocked")
        addresses.append(str(address))
    return addresses


def system_resolver(hostname: str) -> list[str]:
    return sorted(
        {
            row[4][0]
            for row in socket.getaddrinfo(
                hostname,
                443,
                type=socket.SOCK_STREAM,
            )
        }
    )


def _validate_url(
    url: str,
    kind: str,
    resolver: Callable[[str], list[str]],
) -> tuple[str, str, str]:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or hostname not in ALLOWED_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or parsed.fragment
        or parsed.path != ALLOWED_PATHS[kind]
    ):
        raise IngestionError("url_policy_rejected")
    addresses = _public_addresses(hostname, resolver)
    target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return hostname, addresses[0], target


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, hostname: str, address: str, timeout: int) -> None:
        super().__init__(
            hostname,
            443,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
        self._address = address

    def connect(self) -> None:
        raw_socket = socket.create_connection(
            (self._address, self.port),
            self.timeout,
        )
        self.sock = self._context.wrap_socket(
            raw_socket,
            server_hostname=self.host,
        )


def real_transport(
    url: str,
    hostname: str,
    address: str,
    target: str,
) -> HttpResponse:
    connection = _PinnedHTTPSConnection(
        hostname,
        address,
        CONNECT_TIMEOUT_SECONDS,
    )
    try:
        connection.request(
            "GET",
            target,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml;q=0.9,text/plain;q=0.8",
                "Accept-Encoding": "gzip, deflate",
                "Host": hostname,
            },
        )
        response = connection.getresponse()
        if connection.sock:
            connection.sock.settimeout(READ_TIMEOUT_SECONDS)
        return HttpResponse(
            response.status,
            dict(response.getheaders()),
            response.read(MAX_BODY_BYTES + 1),
        )
    except (OSError, http.client.HTTPException) as error:
        raise IngestionError("transport_failed", transient=True) from error
    finally:
        connection.close()


def _list_query_page(
    url: str,
    source: Any,
    expected_page: int | None = None,
) -> int:
    try:
        params = parse_qs(
            urlparse(url).query,
            keep_blank_values=True,
            strict_parsing=True,
        )
    except ValueError as error:
        raise IngestionError("url_policy_rejected") from error
    if source.board_id == "biz-community-notice":
        expected_keys = {"mode", "articleLimit", "article.offset"}
        page_size = getattr(source, "page_size", 10)
        raw_offset = params.get("article.offset", [""])[0]
        if (
            set(params) != expected_keys
            or any(len(params[key]) != 1 for key in expected_keys)
            or params["mode"][0] != "list"
            or params["articleLimit"][0] != str(page_size)
            or re.fullmatch(r"0|[1-9][0-9]*", raw_offset) is None
            or int(raw_offset) % page_size != 0
        ):
            raise IngestionError("url_policy_rejected")
        page = int(raw_offset) // page_size + 1
        if expected_page is not None and page != expected_page:
            raise IngestionError("url_policy_rejected")
        return page
    expected_keys = {"pageIndex", "pageItm", "searchGbn", "searchOrderSort"}
    if (
        set(params) != expected_keys
        or any(len(params[key]) != 1 for key in expected_keys)
        or re.fullmatch(r"[1-9][0-9]*", params["pageIndex"][0]) is None
        or params["pageItm"][0] != str(getattr(source, "page_size", 10))
        or params["searchGbn"][0] != "0"
        or params["searchOrderSort"][0] != "0"
    ):
        raise IngestionError("url_policy_rejected")
    page = int(params["pageIndex"][0])
    if expected_page is not None and page != expected_page:
        raise IngestionError("url_policy_rejected")
    return page


def _validate_source_url(
    url: str,
    kind: str,
    source: Any,
    resolver: Callable[[str], list[str]],
    expected_list_page: int | None = None,
    enforce_paged_list_query: bool = True,
) -> tuple[str, str, str]:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if source.board_id == "biz-community-notice":
        if (
            kind != "list"
            or parsed.scheme != "https"
            or hostname != "biz.kangwon.ac.kr"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.fragment
            or parsed.path != "/biz/community/notice.do"
        ):
            raise IngestionError("url_policy_rejected")
        _list_query_page(url, source, expected_list_page)
        addresses = _public_addresses(hostname, resolver)
        target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        return hostname, addresses[0], target
    expected_path = f"/ko/bbs/{source.board_id}/{kind}.do"
    if (
        kind not in {"list", "detail"}
        or parsed.scheme != "https"
        or hostname not in ALLOWED_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or parsed.fragment
        or parsed.path != expected_path
    ):
        raise IngestionError("url_policy_rejected")
    if kind == "list" and enforce_paged_list_query:
        _list_query_page(url, source, expected_list_page)
    elif kind == "detail":
        params = parse_qs(
            parsed.query,
            keep_blank_values=True,
            strict_parsing=True,
        )
        if (
            set(params) != {"pstSn"}
            or len(params["pstSn"]) != 1
            or re.fullmatch(r"[0-9]+", params["pstSn"][0]) is None
        ):
            raise IngestionError("url_policy_rejected")
    addresses = _public_addresses(hostname, resolver)
    target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return hostname, addresses[0], target


class SourceNetworkClient:
    """A source-bound network boundary with capped retry/backoff and pacing."""

    _enforces_paged_list_query = True

    def __init__(
        self,
        *,
        source: Any,
        resolver: Callable[[str], list[str]],
        transport: Callable[[str, str, str, str], HttpResponse],
        sleep: Callable[[float], None],
        request_budget: RequestBudget | None = None,
    ) -> None:
        self.source = source
        self._resolver = resolver
        self._transport = transport
        self._sleep = sleep
        self._request_budget = request_budget

    @property
    def source_board_id(self) -> object:
        return getattr(self.source, "board_id", None)

    @property
    def enforces_paged_list_query(self) -> bool:
        return self._enforces_paged_list_query

    def uses_request_budget(self, request_budget: object) -> bool:
        return self._request_budget is request_budget

    def _validate(
        self,
        url: str,
        kind: str,
        expected_list_page: int | None = None,
    ) -> tuple[str, str, str]:
        if kind == "robots":
            if self.source.board_id == "biz-community-notice":
                parsed = urlparse(url)
                hostname = (parsed.hostname or "").lower().rstrip(".")
                if (
                    parsed.scheme != "https"
                    or hostname != "biz.kangwon.ac.kr"
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.port not in (None, 443)
                    or parsed.path != "/robots.txt"
                    or parsed.params
                    or parsed.query
                    or parsed.fragment
                ):
                    raise IngestionError("url_policy_rejected")
                addresses = _public_addresses(hostname, self._resolver)
                return hostname, addresses[0], parsed.path
            return _validate_url(url, "robots", self._resolver)
        return _validate_source_url(
            url,
            kind,
            self.source,
            self._resolver,
            expected_list_page,
            self._enforces_paged_list_query,
        )

    def fetch(
        self,
        url: str,
        kind: str,
        before_request: Callable[[str, str], None] | None = None,
    ) -> tuple[bytes, str]:
        current = url
        expected_list_page = (
            _list_query_page(url, self.source)
            if kind == "list" and self._enforces_paged_list_query
            else None
        )
        redirects = 0
        attempts = 0
        legacy_requests: int | None = (
            0 if self._request_budget is None else None
        )
        while True:
            try:
                hostname, address, target = self._validate(
                    current,
                    kind,
                    expected_list_page,
                )
                if before_request is not None:
                    before_request(current, kind)
                if (
                    legacy_requests is not None
                    and legacy_requests >= MAX_HTTP_REQUESTS
                ):
                    raise IngestionError("request_budget_exhausted")
                self._sleep(MIN_REQUEST_INTERVAL_SECONDS)
                if self._request_budget is not None:
                    self._request_budget.consume()
                response = self._transport(current, hostname, address, target)
                if legacy_requests is not None:
                    legacy_requests += 1
                headers = {
                    str(key).lower(): str(value)
                    for key, value in response.headers.items()
                }
                if response.status in {301, 302, 303, 307, 308}:
                    location = headers.get("location")
                    if not location or redirects >= MAX_REDIRECTS:
                        raise IngestionError("redirect_rejected")
                    current = urljoin(current, location)
                    redirects += 1
                    continue
                if response.status in TRANSIENT_STATUS_CODES:
                    raise IngestionError(
                        "transient_http_failure",
                        transient=True,
                    )
                if response.status < 200 or response.status >= 300:
                    raise IngestionError("http_status_failure")
                body = _decompress_limited(
                    response.body,
                    headers.get("content-encoding", ""),
                )
                content_type = headers.get("content-type", "").lower()
                media_type = content_type.split(";", 1)[0].strip()
                allowed = (
                    {"text/plain"}
                    if kind == "robots"
                    else {"text/html", "application/xhtml+xml"}
                )
                if media_type not in allowed:
                    raise IngestionError("content_type_rejected")
                return body, content_type
            except IngestionError as error:
                if error.transient and attempts < MAX_ATTEMPTS - 1:
                    self._sleep(2**attempts)
                    attempts += 1
                    continue
                raise


class SourceRobotsPolicy:
    def __init__(self, network: SourceNetworkClient) -> None:
        self._network = network
        self._by_origin: dict[str, robotparser.RobotFileParser] = {}

    def _for_origin(self, hostname: str) -> robotparser.RobotFileParser:
        cached = self._by_origin.get(hostname)
        if cached is not None:
            return cached
        robots_url = f"https://{hostname}/robots.txt"
        try:
            body, content_type = self._network.fetch(robots_url, "robots")
            parser = robotparser.RobotFileParser()
            parser.set_url(robots_url)
            parser.parse(decode_html(body, content_type).splitlines())
        except (IngestionError, ValueError, UnicodeError) as error:
            raise IngestionError("robots_unavailable") from error
        self._by_origin[hostname] = parser
        return parser

    def ensure_allowed(self, url: str, kind: str) -> None:
        if kind not in {"list", "detail"}:
            return
        hostname, _address, _target = self._network._validate(url, kind)
        if not self._for_origin(hostname).can_fetch(USER_AGENT, url):
            raise IngestionError("robots_disallow")


__all__ = [
    "HttpResponse",
    "IngestionError",
    "SourceNetworkClient",
    "SourceRobotsPolicy",
    "decode_html",
    "real_transport",
    "system_resolver",
]
