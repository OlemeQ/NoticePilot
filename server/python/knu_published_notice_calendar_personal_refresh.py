#!/usr/bin/env python3
"""Bounded personal refresh entry point for configured published-notice boards."""

from __future__ import annotations

import ipaddress
import os
import signal
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse


_PACKAGE_ROOT = (
    Path(__file__).resolve().parents[2] / "packages" / "noticepilot-knu-crawler"
)
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from knu_incremental_contracts import (  # noqa: E402
    IncrementalSourceSpec,
    PERSONAL_CALENDAR_CONFIG,
)
from knu_incremental_scanner import RequestBudget  # noqa: E402
from knu_foundation_loader import load_foundation  # noqa: E402
from knu_public_bbs_adapters import (  # noqa: E402
    BUSINESS_NOTICE_BOARD_ID,
    make_board_adapter,
)
from knu_published_notice_calendar_operator import (  # noqa: E402
    PublishedNoticeRefreshReport,
    refresh_published_notice_boards,
)
from knu_source_transport import (  # noqa: E402
    SourceNetworkClient,
    real_transport,
    system_resolver,
)
from noticepilot_published_notice_calendar import (  # noqa: E402
    AUTHORIZED_INSTITUTION_ID,
)
from persistence.postgres_published_notice_calendar_store import (  # noqa: E402
    PostgresPublishedNoticeCalendarStore,
)


DATABASE_URL_ENV = "NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL"
GENERIC_FAILURE = "Published notice personal refresh failed."
DEADLINE_SECONDS = (
    PERSONAL_CALENDAR_CONFIG.collection.refresh.deadline_seconds
)
PERSONAL_DATABASE = "noticepilot_local"
PERSONAL_DATABASE_USER = "noticepilot_local"
PERSONAL_DATABASE_PORT = 55433
BUSINESS_REFRESH_MAXIMUM_PAGES = 3


def _source_specs(
    board_ids: tuple[str, ...],
    *,
    maximum_pages: int,
) -> tuple[IncrementalSourceSpec, ...]:
    collection = PERSONAL_CALENDAR_CONFIG.collection
    return tuple(
        IncrementalSourceSpec(
            source_id=f"published-notice-personal-{board_id}",
            board_id=board_id,
            mode="incremental",
            complete_list_snapshot=False,
            page_size=collection.page_size,
            maximum_pages=(
                BUSINESS_REFRESH_MAXIMUM_PAGES
                if board_id == BUSINESS_NOTICE_BOARD_ID
                else maximum_pages
            ),
            maximum_notices=collection.maximum_unique_notices,
            maximum_source_http_requests=(
                collection.maximum_physical_requests_per_board
            ),
            frontier_window_size=collection.frontier_window_size,
        )
        for board_id in board_ids
    )


REFRESH_SOURCE_SPECS = _source_specs(
    PERSONAL_CALENDAR_CONFIG.refresh_board_ids,
    maximum_pages=PERSONAL_CALENDAR_CONFIG.collection.refresh.maximum_pages,
)
PERSONAL_SOURCE_SPECS = REFRESH_SOURCE_SPECS
_LOCAL_CONTAINER_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)


class PersonalRefreshError(RuntimeError):
    """Stable private failure without source, database, or filesystem details."""


class _PersonalRefreshDeadline(BaseException):
    pass


def _database_name(database_url: object) -> str:
    if not isinstance(database_url, str) or not database_url:
        raise PersonalRefreshError("database_invalid")
    try:
        parsed = urlparse(database_url)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        database_name = unquote(parsed.path.removeprefix("/"))
        port = parsed.port
    except (TypeError, ValueError):
        raise PersonalRefreshError("database_invalid") from None
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or parsed.params
        or parsed.query
        or parsed.fragment
        or parsed.path.count("/") != 1
        or hostname not in {"127.0.0.1", "localhost"}
        or port != PERSONAL_DATABASE_PORT
        or parsed.username != PERSONAL_DATABASE_USER
        or not parsed.password
        or database_name != PERSONAL_DATABASE
    ):
        raise PersonalRefreshError("database_invalid")
    return database_name


def _connect_database(database_url: str) -> Any:
    try:
        import psycopg

        return psycopg.connect(
            database_url,
            connect_timeout=5,
            application_name="noticepilot_published_notice_personal_refresh_v01",
        )
    except Exception:
        raise PersonalRefreshError("database_unavailable") from None


def _is_local_server_address(value: object) -> bool:
    if value is None:
        return True
    try:
        address = ipaddress.ip_interface(str(value)).ip
    except ValueError:
        return False
    return address.is_loopback or any(
        address.version == network.version and address in network
        for network in _LOCAL_CONTAINER_NETWORKS
    )


def require_personal_postgres17(
    database_url: str,
    *,
    connector: Callable[[str], Any] | None = None,
) -> None:
    """Require the exact loopback personal database before any network request."""

    expected_database = _database_name(database_url)
    connection_factory = connector or _connect_database
    if not callable(connection_factory):
        raise PersonalRefreshError("database_invalid")
    try:
        with connection_factory(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT current_database(), current_setting('server_version_num'), "
                    "inet_server_addr()::text"
                )
                row = cursor.fetchone()
        if not isinstance(row, tuple) or len(row) != 3:
            raise ValueError
        current_database, server_version, server_address = row
        if (
            current_database != expected_database
            or not 170000 <= int(server_version) < 180000
            or not _is_local_server_address(server_address)
        ):
            raise ValueError
    except PersonalRefreshError:
        raise
    except Exception:
        raise PersonalRefreshError("database_invalid") from None


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _default_network_factory(
    source: IncrementalSourceSpec,
    request_budget: RequestBudget,
    resolver: Callable[[str], list[str]],
    transport: Callable[..., Any],
    sleep: Callable[[float], None],
) -> SourceNetworkClient:
    return SourceNetworkClient(
        source=source,
        resolver=resolver,
        transport=transport,
        sleep=sleep,
        request_budget=request_budget,
    )


def run_personal_refresh(
    *,
    database_url: str,
    database_guard: Callable[[str], None] = require_personal_postgres17,
    store_factory: Callable[[str], Any] = PostgresPublishedNoticeCalendarStore,
    foundation_loader: Callable[[Path], Any] = load_foundation,
    adapter_factory: Callable[[str, Any], Any] = (
        lambda board_id, foundation: make_board_adapter(board_id, foundation)
    ),
    network_factory: Callable[..., Any] = _default_network_factory,
    refresh: Callable[..., PublishedNoticeRefreshReport] = (
        refresh_published_notice_boards
    ),
    resolver: Callable[[str], list[str]] = system_resolver,
    transport: Callable[..., Any] = real_transport,
    sleep: Callable[[float], None] = time.sleep,
    observed_at: Callable[[], str] = _now_utc_iso,
) -> PublishedNoticeRefreshReport:
    """Run one fixed seven-source incremental personal refresh."""

    if any(
        not callable(value)
        for value in (
            database_guard,
            store_factory,
            foundation_loader,
            adapter_factory,
            network_factory,
            refresh,
            resolver,
            transport,
            sleep,
            observed_at,
        )
    ):
        raise PersonalRefreshError("refresh_invalid")
    try:
        database_guard(database_url)
        store = store_factory(database_url)
        source_specs = REFRESH_SOURCE_SPECS
        checkpoints = tuple(
            store.load_checkpoint(AUTHORIZED_INSTITUTION_ID, source.board_id)
            for source in source_specs
        )
        if any(value is None for value in checkpoints):
            raise PersonalRefreshError("bootstrap_required")
        foundation = foundation_loader(_PACKAGE_ROOT)

        def make_adapter(board_id: str) -> Any:
            return adapter_factory(board_id, foundation)

        def make_network(
            source: IncrementalSourceSpec,
            request_budget: RequestBudget,
        ) -> Any:
            return network_factory(
                source,
                request_budget,
                resolver,
                transport,
                sleep,
            )

        report = refresh(
            source_specs=source_specs,
            adapter_factory=make_adapter,
            network_factory=make_network,
            store=store,
            observed_at=observed_at(),
            confirm_bootstrap=False,
        )
        if not isinstance(report, PublishedNoticeRefreshReport):
            raise PersonalRefreshError("refresh_invalid")
        return report
    except PersonalRefreshError:
        raise
    except Exception:
        raise PersonalRefreshError("refresh_failed") from None


def _run_with_deadline(
    runner: Callable[..., PublishedNoticeRefreshReport],
    **kwargs: object,
) -> PublishedNoticeRefreshReport:
    def deadline_handler(_signum: int, _frame: object) -> None:
        raise _PersonalRefreshDeadline()

    previous = signal.signal(signal.SIGALRM, deadline_handler)
    signal.setitimer(signal.ITIMER_REAL, DEADLINE_SECONDS)
    try:
        return runner(**kwargs)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: Callable[..., PublishedNoticeRefreshReport] = run_personal_refresh,
) -> int:
    """Execute only the exact personal refresh command."""

    arguments = tuple(sys.argv[1:] if argv is None else argv)
    environment = os.environ if environ is None else environ
    try:
        if arguments == ("refresh",):
            operation = runner
        else:
            raise PersonalRefreshError("arguments_invalid")
        report = _run_with_deadline(
            operation,
            database_url=environment.get(DATABASE_URL_ENV, ""),
        )
        print(report.to_json())
        return {"clean": 0, "partial": 2, "failed": 1}[report.state]
    except (Exception, _PersonalRefreshDeadline):
        print(GENERIC_FAILURE, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "DATABASE_URL_ENV",
    "DEADLINE_SECONDS",
    "GENERIC_FAILURE",
    "PERSONAL_SOURCE_SPECS",
    "REFRESH_SOURCE_SPECS",
    "PersonalRefreshError",
    "main",
    "require_personal_postgres17",
    "run_personal_refresh",
]
