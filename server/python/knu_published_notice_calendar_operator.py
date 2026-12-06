"""Private list-only refresh boundary for published-notice calendars."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


_PACKAGE_ROOT = (
    Path(__file__).resolve().parents[2] / "packages" / "noticepilot-knu-crawler"
)
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from knu_incremental_contracts import (  # noqa: E402
    AUTHORIZED_BOARD_IDS,
    AUTHORIZED_BOARD_ORDER,
    IncrementalCollectionError,
    IncrementalSourceSpec,
)
from knu_incremental_scanner import RequestBudget  # noqa: E402
from knu_notice_listing_collection import (  # noqa: E402
    ListingScanResult,
    scan_notice_listing_pages,
)
from knu_public_bbs_adapters import KnuPublicBbsAdapter  # noqa: E402
from knu_source_transport import (  # noqa: E402
    IngestionError,
    SourceNetworkClient,
    SourceRobotsPolicy,
    decode_html,
)
from noticepilot_published_notice_calendar import (  # noqa: E402
    AUTHORIZED_INSTITUTION_ID,
)
from noticepilot_published_notice_ics import (  # noqa: E402
    serialize_published_notice_calendar_ics,
)
from persistence.postgres_published_notice_calendar_store import (  # noqa: E402
    PublishedNoticeCalendarStoreConflict,
    PublishedNoticeCalendarStoreError,
    PublishedNoticeCalendarStoreIntegrityError,
    PublishedNoticeObservationBatchItem,
    PublishedNoticePersistResult,
)


REPORT_SCHEMA = "noticepilot.publishedNoticeRefreshReport.v0.1"
_SAFE_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_SAFE_COLLECTION_CODES = frozenset(
    {
        "adapter_invalid",
        "duplicate_listing_conflict",
        "empty_first_page",
        "end_of_list_without_frontier",
        "frontier_unavailable",
        "http_status_failure",
        "invalid_rows",
        "list_page_unavailable",
        "listing_invalid",
        "listing_scanner_invalid",
        "maximum_notices_reached",
        "maximum_pinned_notices_reached",
        "maximum_pages_reached",
        "maximum_run_http_requests_reached",
        "maximum_source_http_requests_exceeded",
        "maximum_source_http_requests_reached",
        "page_diagnostics",
        "pagination_invalid",
        "redirect_rejected",
        "request_budget_exhausted",
        "response_decode_failed",
        "robots_disallow",
        "robots_unavailable",
        "source_response_invalid",
        "transient_http_failure",
        "url_policy_rejected",
    }
)
_SAFE_OPERATOR_CODES = frozenset(
    {
        "adapter_invalid",
        "network_invalid",
        "operator_invalid",
        "store_invalid",
    }
)


class PublishedNoticeOperatorError(RuntimeError):
    """A stable private-operator failure that never exposes an exception body."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class PublishedNoticeBoardRefreshResult:
    board_id: str
    state: Literal["clean", "partial", "failed"]
    page_count: int
    physical_request_count: int
    valid_count: int
    invalid_count: int
    inserted_count: int
    updated_count: int
    unchanged_count: int
    stale_count: int
    conflict_count: int
    preserved_count: int
    checkpoint_advanced: bool
    failure_codes: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "boardId": self.board_id,
            "state": self.state,
            "pageCount": self.page_count,
            "physicalRequestCount": self.physical_request_count,
            "validCount": self.valid_count,
            "invalidCount": self.invalid_count,
            "insertedCount": self.inserted_count,
            "updatedCount": self.updated_count,
            "unchangedCount": self.unchanged_count,
            "staleCount": self.stale_count,
            "conflictCount": self.conflict_count,
            "preservedCount": self.preserved_count,
            "checkpointAdvanced": self.checkpoint_advanced,
            "failureCodes": list(self.failure_codes),
        }


@dataclass(frozen=True, slots=True)
class PublishedNoticeRefreshReport:
    state: Literal["clean", "partial", "failed"]
    boards: tuple[PublishedNoticeBoardRefreshResult, ...]
    page_count: int
    physical_request_count: int
    valid_count: int
    invalid_count: int
    inserted_count: int
    updated_count: int
    unchanged_count: int
    stale_count: int
    conflict_count: int
    preserved_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "schemaVersion": REPORT_SCHEMA,
            "institutionId": AUTHORIZED_INSTITUTION_ID,
            "state": self.state,
            "boardCount": len(self.boards),
            "pageCount": self.page_count,
            "physicalRequestCount": self.physical_request_count,
            "validCount": self.valid_count,
            "invalidCount": self.invalid_count,
            "insertedCount": self.inserted_count,
            "updatedCount": self.updated_count,
            "unchangedCount": self.unchanged_count,
            "staleCount": self.stale_count,
            "conflictCount": self.conflict_count,
            "preservedCount": self.preserved_count,
            "boards": [board.to_dict() for board in self.boards],
        }

    def to_json(self) -> str:
        return json.dumps(
            self.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )


def _collection_code(value: object) -> str:
    if (
        isinstance(value, str)
        and _SAFE_CODE_RE.fullmatch(value) is not None
        and value in _SAFE_COLLECTION_CODES
    ):
        return value
    return "collection_failed"


def _operator_code(value: object) -> str:
    if isinstance(value, str) and value in _SAFE_OPERATOR_CODES:
        return value
    return "refresh_failed"


def _validate_sources(source_specs: object) -> tuple[IncrementalSourceSpec, ...]:
    if (
        isinstance(source_specs, (str, bytes))
        or not isinstance(source_specs, Sequence)
        or not source_specs
    ):
        raise PublishedNoticeOperatorError("operator_invalid")
    sources = tuple(source_specs)
    if any(
        not isinstance(source, IncrementalSourceSpec)
        or source.board_id not in AUTHORIZED_BOARD_IDS
        or source.mode != "incremental"
        or source.complete_list_snapshot is not False
        or type(source.maximum_source_http_requests) is not int
        or source.maximum_source_http_requests <= 0
        for source in sources
    ):
        raise PublishedNoticeOperatorError("operator_invalid")
    if len({source.board_id for source in sources}) != len(sources):
        raise PublishedNoticeOperatorError("operator_invalid")
    if len({source.source_id for source in sources}) != len(sources):
        raise PublishedNoticeOperatorError("operator_invalid")
    selected = {source.board_id for source in sources}
    if tuple(source.board_id for source in sources) != tuple(
        board_id for board_id in AUTHORIZED_BOARD_ORDER if board_id in selected
    ):
        raise PublishedNoticeOperatorError("operator_invalid")
    return sources


def _validate_operator_inputs(
    *,
    adapter_factory: object,
    network_factory: object,
    store: object,
    observed_at: object,
    confirm_bootstrap: object,
) -> None:
    if (
        not callable(adapter_factory)
        or not callable(network_factory)
        or not isinstance(observed_at, str)
        or not observed_at
        or not isinstance(confirm_bootstrap, bool)
        or not callable(getattr(store, "load_checkpoint", None))
        or not callable(getattr(store, "apply_observation_batch", None))
        or not callable(getattr(store, "list_entries", None))
    ):
        raise PublishedNoticeOperatorError("operator_invalid")


def _empty_board_result(
    board_id: str,
    *,
    physical_request_count: int,
    code: str,
    scan: ListingScanResult | None = None,
) -> PublishedNoticeBoardRefreshResult:
    failure_codes = (
        []
        if scan is None
        else [_collection_code(value) for value in scan.failure_codes]
    )
    failure_codes.append(code)
    return PublishedNoticeBoardRefreshResult(
        board_id=board_id,
        state="failed",
        page_count=0 if scan is None else scan.page_count,
        physical_request_count=(
            physical_request_count
            if scan is None
            else scan.physical_request_count
        ),
        valid_count=0 if scan is None else scan.valid_count,
        invalid_count=0 if scan is None else scan.invalid_count,
        inserted_count=0,
        updated_count=0,
        unchanged_count=0,
        stale_count=0,
        conflict_count=0,
        preserved_count=0,
        checkpoint_advanced=False,
        failure_codes=tuple(dict.fromkeys(failure_codes)),
    )


def _validate_network(
    network: object,
    source: IncrementalSourceSpec,
    request_budget: RequestBudget,
) -> SourceNetworkClient:
    if (
        type(network) is not SourceNetworkClient
        or not network.uses_request_budget(request_budget)
        or network.enforces_paged_list_query is not True
        or network.source_board_id != source.board_id
    ):
        raise PublishedNoticeOperatorError("network_invalid")
    return network


def _validate_persist_result(value: object) -> PublishedNoticePersistResult:
    if not isinstance(value, PublishedNoticePersistResult):
        raise PublishedNoticeOperatorError("store_invalid")
    counts = (
        value.inserted,
        value.updated,
        value.unchanged,
        value.stale,
        value.conflicts,
        value.preserved,
    )
    if (
        any(type(count) is not int or count < 0 for count in counts)
        or not isinstance(value.checkpoint_advanced, bool)
    ):
        raise PublishedNoticeOperatorError("store_invalid")
    return value


def _merge_board_result(
    scan: ListingScanResult,
    persisted: PublishedNoticePersistResult,
) -> PublishedNoticeBoardRefreshResult:
    state = scan.state
    failure_codes = [_collection_code(code) for code in scan.failure_codes]
    if persisted.conflicts:
        state = "partial"
        failure_codes.append("observation_conflict")
    if persisted.stale:
        state = "partial"
        failure_codes.append("stale_observation")
    return PublishedNoticeBoardRefreshResult(
        board_id=scan.board_id,
        state=state,
        page_count=scan.page_count,
        physical_request_count=scan.physical_request_count,
        valid_count=scan.valid_count,
        invalid_count=scan.invalid_count,
        inserted_count=persisted.inserted,
        updated_count=persisted.updated,
        unchanged_count=persisted.unchanged,
        stale_count=persisted.stale,
        conflict_count=persisted.conflicts,
        preserved_count=persisted.preserved,
        checkpoint_advanced=persisted.checkpoint_advanced,
        failure_codes=tuple(dict.fromkeys(failure_codes)),
    )


def _staged_board_result(
    scan: ListingScanResult,
) -> PublishedNoticeBoardRefreshResult:
    return PublishedNoticeBoardRefreshResult(
        board_id=scan.board_id,
        state=scan.state,
        page_count=scan.page_count,
        physical_request_count=scan.physical_request_count,
        valid_count=scan.valid_count,
        invalid_count=scan.invalid_count,
        inserted_count=0,
        updated_count=0,
        unchanged_count=0,
        stale_count=0,
        conflict_count=0,
        preserved_count=0,
        checkpoint_advanced=False,
        failure_codes=tuple(
            dict.fromkeys(_collection_code(code) for code in scan.failure_codes)
        ),
    )


def _scan_board(
    *,
    source: IncrementalSourceSpec,
    adapter: KnuPublicBbsAdapter,
    network: SourceNetworkClient,
    request_budget: RequestBudget,
    prior_checkpoint: object,
    observed_at: str,
    confirm_bootstrap: bool,
) -> ListingScanResult:
    robots = SourceRobotsPolicy(network)

    def fetch_page(page_index: int):
        try:
            list_url = adapter.build_list_url(
                page_index,
                page_size=source.page_size,
            )
            robots.ensure_allowed(list_url, "list")
            body, content_type = network.fetch(
                list_url,
                "list",
                robots.ensure_allowed,
            )
            decoded = decode_html(body, content_type)
            return adapter.parse_list_page(decoded, page_index=page_index)
        except IncrementalCollectionError:
            raise
        except IngestionError as error:
            raise IncrementalCollectionError(
                _collection_code(error.code)
            ) from None
        except Exception:
            raise IncrementalCollectionError("list_page_unavailable") from None

    return scan_notice_listing_pages(
        adapter=adapter,
        source_spec=source,
        prior_checkpoint=prior_checkpoint,
        confirm_bootstrap=confirm_bootstrap,
        fetch_page=fetch_page,
        observed_at=observed_at,
        physical_request_count=lambda: request_budget.source_used,
    )


def _aggregate_report(
    boards: tuple[PublishedNoticeBoardRefreshResult, ...],
    physical_request_count: int,
) -> PublishedNoticeRefreshReport:
    states = {board.state for board in boards}
    state: Literal["clean", "partial", "failed"]
    if states == {"clean"}:
        state = "clean"
    elif states == {"failed"}:
        state = "failed"
    else:
        state = "partial"
    return PublishedNoticeRefreshReport(
        state=state,
        boards=boards,
        page_count=sum(board.page_count for board in boards),
        physical_request_count=physical_request_count,
        valid_count=sum(board.valid_count for board in boards),
        invalid_count=sum(board.invalid_count for board in boards),
        inserted_count=sum(board.inserted_count for board in boards),
        updated_count=sum(board.updated_count for board in boards),
        unchanged_count=sum(board.unchanged_count for board in boards),
        stale_count=sum(board.stale_count for board in boards),
        conflict_count=sum(board.conflict_count for board in boards),
        preserved_count=sum(board.preserved_count for board in boards),
    )


def refresh_published_notice_boards(
    *,
    source_specs: Sequence[IncrementalSourceSpec],
    adapter_factory: Callable[[str], KnuPublicBbsAdapter],
    network_factory: Callable[
        [IncrementalSourceSpec, RequestBudget],
        SourceNetworkClient,
    ],
    store: object,
    observed_at: str,
    confirm_bootstrap: bool,
) -> PublishedNoticeRefreshReport:
    """Stage every authorized source and persist only one all-clean batch."""

    sources = _validate_sources(source_specs)
    _validate_operator_inputs(
        adapter_factory=adapter_factory,
        network_factory=network_factory,
        store=store,
        observed_at=observed_at,
        confirm_bootstrap=confirm_bootstrap,
    )
    request_budget = RequestBudget(
        run_limit=sum(source.maximum_source_http_requests for source in sources)
    )
    staged: list[ListingScanResult | PublishedNoticeBoardRefreshResult] = []

    for source in sources:
        try:
            prior_checkpoint = store.load_checkpoint(
                AUTHORIZED_INSTITUTION_ID,
                source.board_id,
            )
        except PublishedNoticeCalendarStoreConflict:
            staged.append(
                _empty_board_result(
                    source.board_id,
                    physical_request_count=0,
                    code="store_conflict",
                )
            )
            continue
        except PublishedNoticeCalendarStoreIntegrityError:
            staged.append(
                _empty_board_result(
                    source.board_id,
                    physical_request_count=0,
                    code="store_integrity_failed",
                )
            )
            continue
        except Exception:
            staged.append(
                _empty_board_result(
                    source.board_id,
                    physical_request_count=0,
                    code="store_unavailable",
                )
            )
            continue

        request_budget.begin_source(source.maximum_source_http_requests)
        try:
            adapter = adapter_factory(source.board_id)
            if (
                not isinstance(adapter, KnuPublicBbsAdapter)
                or adapter.board_id != source.board_id
            ):
                raise PublishedNoticeOperatorError("adapter_invalid")
            network = _validate_network(
                network_factory(source, request_budget),
                source,
                request_budget,
            )
            staged.append(
                _scan_board(
                    source=source,
                    adapter=adapter,
                    network=network,
                    request_budget=request_budget,
                    prior_checkpoint=prior_checkpoint,
                    observed_at=observed_at,
                    confirm_bootstrap=confirm_bootstrap,
                )
            )
        except PublishedNoticeOperatorError as error:
            staged.append(
                _empty_board_result(
                    source.board_id,
                    physical_request_count=request_budget.source_used,
                    code=_operator_code(error.code),
                )
            )
        except (IncrementalCollectionError, IngestionError) as error:
            staged.append(
                _empty_board_result(
                    source.board_id,
                    physical_request_count=request_budget.source_used,
                    code=_collection_code(error.code),
                )
            )
        except Exception:
            staged.append(
                _empty_board_result(
                    source.board_id,
                    physical_request_count=request_budget.source_used,
                    code="refresh_failed",
                )
            )

    if any(
        not isinstance(value, ListingScanResult) or value.state != "clean"
        for value in staged
    ):
        results = tuple(
            _staged_board_result(value)
            if isinstance(value, ListingScanResult)
            else value
            for value in staged
        )
        return _aggregate_report(results, request_budget.run_used)

    scans = tuple(value for value in staged if isinstance(value, ListingScanResult))
    observations = tuple(
        PublishedNoticeObservationBatchItem(
            institution_id=AUTHORIZED_INSTITUTION_ID,
            board_id=scan.board_id,
            listings=scan.listings,
            checkpoint_update=scan.checkpoint_update,
        )
        for scan in scans
    )
    try:
        persisted_values = store.apply_observation_batch(observations=observations)
        if (
            isinstance(persisted_values, (str, bytes))
            or not isinstance(persisted_values, Sequence)
            or len(persisted_values) != len(scans)
        ):
            raise PublishedNoticeOperatorError("store_invalid")
        persisted = tuple(
            _validate_persist_result(value) for value in persisted_values
        )
        if any(value.stale or value.conflicts for value in persisted):
            raise PublishedNoticeCalendarStoreConflict(
                "published notice batch was not clean"
            )
        results = tuple(
            _merge_board_result(scan, result)
            for scan, result in zip(scans, persisted, strict=True)
        )
    except PublishedNoticeCalendarStoreConflict:
        results = tuple(
            _empty_board_result(
                scan.board_id,
                physical_request_count=scan.physical_request_count,
                code="store_conflict",
                scan=scan,
            )
            for scan in scans
        )
    except PublishedNoticeCalendarStoreIntegrityError:
        results = tuple(
            _empty_board_result(
                scan.board_id,
                physical_request_count=scan.physical_request_count,
                code="store_integrity_failed",
                scan=scan,
            )
            for scan in scans
        )
    except PublishedNoticeOperatorError:
        results = tuple(
            _empty_board_result(
                scan.board_id,
                physical_request_count=scan.physical_request_count,
                code="store_invalid",
                scan=scan,
            )
            for scan in scans
        )
    except Exception:
        results = tuple(
            _empty_board_result(
                scan.board_id,
                physical_request_count=scan.physical_request_count,
                code="store_unavailable",
                scan=scan,
            )
            for scan in scans
        )
    return _aggregate_report(results, request_budget.run_used)


def render_last_verified_published_notice_feed(
    *,
    store: object,
    institution_id: str,
    board_ids: Sequence[str],
    calendar_name: str,
) -> bytes:
    """Render only durable entries, preserving last-good data after refresh failure."""

    if (
        institution_id != AUTHORIZED_INSTITUTION_ID
        or isinstance(board_ids, (str, bytes))
        or not isinstance(board_ids, Sequence)
        or not board_ids
        or len(set(board_ids)) != len(board_ids)
        or any(board_id not in AUTHORIZED_BOARD_IDS for board_id in board_ids)
        or not callable(getattr(store, "list_entries", None))
    ):
        raise PublishedNoticeOperatorError("feed_invalid")
    try:
        entries = store.list_entries(institution_id, tuple(board_ids))
        return serialize_published_notice_calendar_ics(
            calendar_name=calendar_name,
            entries=entries,
        )
    except Exception:
        raise PublishedNoticeOperatorError("feed_unavailable") from None


__all__ = [
    "PublishedNoticeBoardRefreshResult",
    "PublishedNoticeOperatorError",
    "PublishedNoticeRefreshReport",
    "refresh_published_notice_boards",
    "render_last_verified_published_notice_feed",
]
