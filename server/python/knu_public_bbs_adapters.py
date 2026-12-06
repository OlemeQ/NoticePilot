"""KNU public-board parsing adapters for the incremental collector.

The Foundation probe owns KNU row, body, and attachment parsing.  This module
only narrows the authorized boards, adapts Foundation values to v2 contracts,
and reads pagination controls from the supplied list HTML.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urljoin, urlparse

from knu_incremental_contracts import (
    AUTHORIZED_BOARD_IDS,
    INSTITUTION_ID,
    IncrementalCollectionError,
    ListItem,
    ListPageResult,
    PERSONAL_CALENDAR_CONFIG,
    ParsedDetail,
)


_BASE_URL = "https://www.kangwon.ac.kr"
_NOTICE_LISTING_SCHEMA = "noticepilot.noticeListing.v0.2"
_ALLOWED_PUBLIC_BBS_HOSTS = frozenset({
    "kangwon.ac.kr",
    "www.kangwon.ac.kr",
})
BUSINESS_NOTICE_BOARD_ID = "biz-community-notice"
_BUSINESS_NOTICE_BASE_URL = "https://biz.kangwon.ac.kr/biz/community/notice.do"
_BUSINESS_NOTICE_DATE_RE = re.compile(
    r"(?P<year>[0-9]{2})\.(?P<month>[0-9]{2})\.(?P<day>[0-9]{2})"
)


@dataclass(frozen=True, slots=True)
class BoardAdapter:
    board_id: str
    board_name: str
    category: str
    complete_list_snapshot: bool = False


@dataclass(frozen=True, slots=True)
class KnuPublicBbsAdapter(BoardAdapter):
    foundation: Any = None

    def build_list_url(self, page_index: int, *, page_size: int = 10) -> str:
        if not isinstance(page_index, int) or isinstance(page_index, bool) or page_index < 1:
            raise IncrementalCollectionError("adapter_invalid")
        if not isinstance(page_size, int) or isinstance(page_size, bool) or page_size < 1:
            raise IncrementalCollectionError("adapter_invalid")
        return (
            f"{_BASE_URL}/ko/bbs/{self.board_id}/list.do?pageIndex={page_index}"
            f"&pageItm={page_size}&searchGbn=0&searchOrderSort=0"
        )

    def build_detail_url(self, pst_sn: str) -> str:
        if (
            not isinstance(pst_sn, str)
            or not pst_sn
            or any(character < "0" or character > "9" for character in pst_sn)
        ):
            raise IncrementalCollectionError("adapter_invalid")
        return f"{_BASE_URL}/ko/bbs/{self.board_id}/detail.do?pstSn={pst_sn}"

    def _canonical_detail_url(
        self,
        raw_url: object,
        parsed_pst_sn: object,
    ) -> str:
        raw_value = str(raw_url)
        try:
            parsed = urlparse(raw_value)
            hostname = (parsed.hostname or "").lower().rstrip(".")
            port = parsed.port
            pairs = parse_qsl(
                parsed.query,
                keep_blank_values=True,
                strict_parsing=True,
            )
        except ValueError:
            return raw_value
        if (
            parsed.scheme != "https"
            or hostname not in _ALLOWED_PUBLIC_BBS_HOSTS
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.fragment
            or parsed.path != f"/ko/bbs/{self.board_id}/detail.do"
        ):
            return raw_value
        raw_pst_sns = [
            value
            for key, value in pairs
            if key == "pstSn"
        ]
        if len(raw_pst_sns) != 1:
            return raw_value
        raw_pst_sn = raw_pst_sns[0]
        if (
            not raw_pst_sn
            or any(character < "0" or character > "9" for character in raw_pst_sn)
        ):
            return raw_value
        if (
            not isinstance(parsed_pst_sn, str)
            or not parsed_pst_sn
            or any(character < "0" or character > "9" for character in parsed_pst_sn)
            or parsed_pst_sn != raw_pst_sn
        ):
            raise IncrementalCollectionError("adapter_invalid")
        return self.build_detail_url(parsed_pst_sn)

    def parse_list_page(self, html: str, *, page_index: int) -> ListPageResult:
        if not isinstance(page_index, int) or isinstance(page_index, bool) or page_index < 1:
            raise IncrementalCollectionError("adapter_invalid")
        base_url = self.build_list_url(page_index)
        foundation_items, _row_scoped, _fallback = self.foundation.parse_list_items(
            html, base_url, self.board_id
        )
        items = tuple(
            ListItem(
                board_id=self.board_id,
                pst_sn=item.pst_sn,
                detail_url=self._canonical_detail_url(
                    item.url,
                    item.pst_sn,
                ),
                title=item.title,
                notice_no=item.notice_no,
                campus_label=item.campus,
                author_label=item.author,
                published_at=item.published_at,
                application_period_start=item.application_period_start,
                application_period_end=item.application_period_end,
                views=item.views,
                pinned=item.is_pinned,
                parse_source=item.parse_source,
                list_position=index,
            )
            for index, item in enumerate(foundation_items, start=1)
        )
        next_page_index, terminal_evidence = self._pagination_state(
            html,
            page_index,
            items,
        )
        return ListPageResult(
            board_id=self.board_id,
            page_index=page_index,
            items=items,
            has_next_page=next_page_index is not None,
            next_page_index=next_page_index,
            diagnostics=(),
            terminal_evidence=terminal_evidence,
        )

    def _pagination_state(
        self,
        html: str,
        page_index: int,
        items: tuple[ListItem, ...],
    ) -> tuple[int | None, bool]:
        soup = self.foundation.BeautifulSoup(html, "lxml")
        containers = soup.select(".pagination")
        if len(containers) > 1:
            raise IncrementalCollectionError("pagination_invalid")
        candidates: list[int] = []
        anchors = () if not containers else containers[0].select("a[href]")
        allowed_query_keys = {
            "pageIndex",
            "pageItm",
            "searchGbn",
            "searchOrderSort",
        }
        for anchor in anchors:
            full_url = urljoin(
                self.build_list_url(page_index),
                str(anchor.get("href")),
            )
            parsed = urlparse(full_url)
            try:
                hostname = (parsed.hostname or "").lower().rstrip(".")
                port = parsed.port
            except ValueError:
                raise IncrementalCollectionError("pagination_invalid") from None
            if (
                parsed.scheme != "https"
                or hostname not in _ALLOWED_PUBLIC_BBS_HOSTS
                or parsed.username is not None
                or parsed.password is not None
                or port not in (None, 443)
                or parsed.fragment
                or parsed.path != f"/ko/bbs/{self.board_id}/list.do"
            ):
                raise IncrementalCollectionError("pagination_invalid")
            query = parse_qs(parsed.query, keep_blank_values=True)
            if not set(query).issubset(allowed_query_keys):
                raise IncrementalCollectionError("pagination_invalid")
            for key, expected in (
                ("pageItm", str(PERSONAL_CALENDAR_CONFIG.collection.page_size)),
                ("searchGbn", "0"),
                ("searchOrderSort", "0"),
            ):
                if key in query and query[key] != [expected]:
                    raise IncrementalCollectionError("pagination_invalid")
            raw_page = query.get("pageIndex", [])
            if len(raw_page) != 1 or not raw_page[0].isdigit():
                raise IncrementalCollectionError("pagination_invalid")
            candidates.append(int(raw_page[0]))
        forward = {candidate for candidate in candidates if candidate > page_index}
        if forward:
            if page_index + 1 not in forward:
                raise IncrementalCollectionError("pagination_invalid")
            return page_index + 1, False
        terminal_marker = bool(
            containers
            and containers[0].select(
                '[data-last="true"], .last[aria-current="page"], '
                '[aria-label*="마지막"][aria-disabled="true"]'
            )
        )
        ordinary_count = sum(not item.pinned for item in items)
        if candidates and not terminal_marker:
            raise IncrementalCollectionError("pagination_invalid")
        if (
            terminal_marker
            or ordinary_count < PERSONAL_CALENDAR_CONFIG.collection.page_size
        ):
            return None, True
        raise IncrementalCollectionError("pagination_invalid")

    def parse_detail_html(self, html: str, *, item: ListItem) -> ParsedDetail:
        if item.board_id != self.board_id:
            raise IncrementalCollectionError("adapter_invalid")
        soup = self.foundation.BeautifulSoup(html, "lxml")
        body_text = self.foundation.extract_body_text(soup)
        attachments = self.foundation.extract_attachments(html, item.detail_url)
        published_override = self.foundation.extract_detail_published_at(soup)
        return ParsedDetail(
            body_text=body_text,
            attachments=tuple(asdict(attachment) for attachment in attachments),
            published_at_override=published_override,
        )


@dataclass(frozen=True, slots=True)
class KnuBusinessNoticeAdapter(KnuPublicBbsAdapter):
    def build_list_url(self, page_index: int, *, page_size: int = 10) -> str:
        if (
            not isinstance(page_index, int)
            or isinstance(page_index, bool)
            or page_index < 1
            or not isinstance(page_size, int)
            or isinstance(page_size, bool)
            or page_size < 1
        ):
            raise IncrementalCollectionError("adapter_invalid")
        offset = (page_index - 1) * page_size
        return (
            f"{_BUSINESS_NOTICE_BASE_URL}?mode=list&articleLimit={page_size}"
            f"&article.offset={offset}"
        )

    def build_detail_url(self, pst_sn: str) -> str:
        if (
            not isinstance(pst_sn, str)
            or not pst_sn
            or not pst_sn.isascii()
            or not pst_sn.isdigit()
        ):
            raise IncrementalCollectionError("adapter_invalid")
        return (
            f"{_BUSINESS_NOTICE_BASE_URL}?mode=view&articleNo={pst_sn}"
            "&article.offset=0&articleLimit=10"
        )

    def _canonical_detail_url(
        self,
        raw_url: object,
        parsed_pst_sn: object,
    ) -> str:
        raw_value = str(raw_url)
        try:
            parsed = urlparse(raw_value)
            hostname = (parsed.hostname or "").lower().rstrip(".")
            port = parsed.port
            query = parse_qs(
                parsed.query,
                keep_blank_values=True,
                strict_parsing=True,
            )
        except ValueError:
            return raw_value
        raw_offsets = query.get("article.offset", [])
        if (
            parsed.scheme != "https"
            or hostname != "biz.kangwon.ac.kr"
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.fragment
            or parsed.path != "/biz/community/notice.do"
            or set(query)
            != {"mode", "articleNo", "article.offset", "articleLimit"}
            or query.get("mode") != ["view"]
            or query.get("articleLimit") != ["10"]
            or query.get("articleNo") != [parsed_pst_sn]
            or len(raw_offsets) != 1
            or not raw_offsets[0].isascii()
            or not raw_offsets[0].isdigit()
            or int(raw_offsets[0]) % PERSONAL_CALENDAR_CONFIG.collection.page_size
            != 0
        ):
            return raw_value
        return self.build_detail_url(str(parsed_pst_sn))

    @staticmethod
    def _published_date(value: object) -> str:
        match = (
            _BUSINESS_NOTICE_DATE_RE.fullmatch(str(value).strip())
            if isinstance(value, str)
            else None
        )
        if match is None:
            raise IncrementalCollectionError("adapter_invalid")
        try:
            parsed = date(
                2000 + int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
        except ValueError:
            raise IncrementalCollectionError("adapter_invalid") from None
        return parsed.isoformat()

    def parse_list_page(self, html: str, *, page_index: int) -> ListPageResult:
        if (
            not isinstance(html, str)
            or not isinstance(page_index, int)
            or isinstance(page_index, bool)
            or page_index < 1
        ):
            raise IncrementalCollectionError("adapter_invalid")
        soup = self.foundation.BeautifulSoup(html, "lxml")
        base_url = self.build_list_url(page_index)
        items: list[ListItem] = []
        invalid_rows = False
        for row in soup.select("table tbody tr"):
            anchor = row.select_one("td.b-td-title a[href*='articleNo=']")
            date_node = row.select_one("td.b-td-title .b-date")
            number_node = row.select_one("td.b-num-box")
            if anchor is None or date_node is None or number_node is None:
                invalid_rows = True
                continue
            raw_url = urljoin(base_url, str(anchor.get("href") or ""))
            try:
                parsed_url = urlparse(raw_url)
                article_values = parse_qs(
                    parsed_url.query,
                    keep_blank_values=True,
                    strict_parsing=True,
                ).get("articleNo", [])
            except ValueError:
                invalid_rows = True
                continue
            if (
                len(article_values) != 1
                or not article_values[0].isascii()
                or not article_values[0].isdigit()
            ):
                invalid_rows = True
                continue
            notice_id = article_values[0]
            detail_url = self._canonical_detail_url(raw_url, notice_id)
            if detail_url != self.build_detail_url(notice_id):
                invalid_rows = True
                continue
            title = " ".join(anchor.stripped_strings)
            if title.startswith("[공지]"):
                title = title.removeprefix("[공지]").strip()
            if not title:
                invalid_rows = True
                continue
            items.append(
                ListItem(
                    board_id=self.board_id,
                    pst_sn=notice_id,
                    detail_url=detail_url,
                    title=title,
                    notice_no=" ".join(number_node.stripped_strings),
                    campus_label="춘천",
                    author_label="경영학전공",
                    published_at=self._published_date(
                        date_node.get_text(" ", strip=True)
                    ),
                    application_period_start=None,
                    application_period_end=None,
                    views="",
                    pinned="b-top-box" in (row.get("class") or []),
                    parse_source="biz_community_notice_list",
                    list_position=len(items) + 1,
                )
            )
        next_page_index = self._next_page_index(html, page_index)
        return ListPageResult(
            board_id=self.board_id,
            page_index=page_index,
            items=tuple(items),
            has_next_page=next_page_index is not None,
            next_page_index=next_page_index,
            diagnostics=("invalid_rows",) if invalid_rows else (),
            terminal_evidence=next_page_index is None,
        )

    def _next_page_index(self, html: str, page_index: int) -> int | None:
        soup = self.foundation.BeautifulSoup(html, "lxml")
        page_size = PERSONAL_CALENDAR_CONFIG.collection.page_size
        current_offset = (page_index - 1) * page_size
        offsets: list[int] = []
        for anchor in soup.select(
            ".b-paging-wrap a[href], .pagination a[href]"
        ):
            full_url = urljoin(
                self.build_list_url(page_index, page_size=page_size),
                str(anchor.get("href") or ""),
            )
            try:
                parsed = urlparse(full_url)
                hostname = (parsed.hostname or "").lower().rstrip(".")
                port = parsed.port
                query = parse_qs(parsed.query)
            except ValueError:
                continue
            raw_offsets = query.get("article.offset", [])
            raw_limits = query.get("articleLimit", [])
            if (
                parsed.scheme != "https"
                or hostname != "biz.kangwon.ac.kr"
                or parsed.username is not None
                or parsed.password is not None
                or port not in (None, 443)
                or parsed.fragment
                or parsed.path != "/biz/community/notice.do"
                or query.get("mode") != ["list"]
                or raw_limits != [str(page_size)]
                or len(raw_offsets) != 1
                or not raw_offsets[0].isascii()
                or not raw_offsets[0].isdigit()
            ):
                continue
            offset = int(raw_offsets[0])
            if offset % page_size == 0:
                offsets.append(offset)
        forward = [offset for offset in offsets if offset > current_offset]
        if forward:
            return min(forward) // page_size + 1
        return None

    def parse_detail_html(self, html: str, *, item: ListItem) -> ParsedDetail:
        raise IncrementalCollectionError("adapter_invalid")


def listing_payload_from_item(
    adapter: KnuPublicBbsAdapter,
    item: ListItem,
    *,
    observed_at: str,
) -> dict[str, str]:
    """Project one trusted list row without fetching or parsing its detail page."""

    if not isinstance(adapter, KnuPublicBbsAdapter) or not isinstance(item, ListItem):
        raise IncrementalCollectionError("adapter_invalid")
    if (
        item.board_id != adapter.board_id
        or not isinstance(item.title, str)
        or not item.title
        or not isinstance(item.published_at, str)
        or not item.published_at
        or not isinstance(observed_at, str)
        or not observed_at
    ):
        raise IncrementalCollectionError("adapter_invalid")
    expected_detail_url = adapter.build_detail_url(item.pst_sn)
    if item.detail_url != expected_detail_url:
        raise IncrementalCollectionError("adapter_invalid")
    return {
        "schemaVersion": _NOTICE_LISTING_SCHEMA,
        "institutionId": INSTITUTION_ID,
        "boardId": item.board_id,
        "noticeId": item.pst_sn,
        "title": item.title,
        "campusLabel": item.campus_label,
        "publishedDate": item.published_at,
        "detailUrl": item.detail_url,
        "observedAt": observed_at,
    }


def make_board_adapter(board_id: str, foundation: Any) -> KnuPublicBbsAdapter:
    if not isinstance(board_id, str) or board_id not in AUTHORIZED_BOARD_IDS:
        raise IncrementalCollectionError("adapter_invalid")
    if foundation is None:
        raise IncrementalCollectionError("adapter_invalid")
    board = next(
        item
        for item in PERSONAL_CALENDAR_CONFIG.boards
        if item.board_id == board_id
    )
    if board_id == BUSINESS_NOTICE_BOARD_ID:
        return KnuBusinessNoticeAdapter(
            board_id,
            board.display_label,
            PERSONAL_CALENDAR_CONFIG.board_source_categories[board_id],
            False,
            foundation,
        )
    return KnuPublicBbsAdapter(
        board_id,
        board.display_label,
        PERSONAL_CALENDAR_CONFIG.board_source_categories[board_id],
        False,
        foundation,
    )
