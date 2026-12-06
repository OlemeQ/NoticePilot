"""Bounded list-only collection for KNU publication-calendar observations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from knu_incremental_contracts import (
    AUTHORIZED_BOARD_IDS,
    IncrementalCollectionError,
    IncrementalSourceSpec,
    ListPageResult,
    PERSONAL_CALENDAR_CONFIG,
)
from knu_public_bbs_adapters import (
    KnuPublicBbsAdapter,
    listing_payload_from_item,
)
from noticepilot_published_notice_calendar import (
    AUTHORIZED_INSTITUTION_ID,
    ListingCheckpointUpdate,
    ListingCollectionCheckpoint,
    NoticeListing,
    PublishedNoticeCalendarError,
    validate_notice_listing,
)


@dataclass(frozen=True, slots=True)
class ListingScanResult:
    source_id: str
    board_id: str
    state: Literal["clean", "partial", "failed"]
    stop_reason: str
    listings: tuple[NoticeListing, ...]
    checkpoint_update: ListingCheckpointUpdate | None
    page_count: int
    physical_request_count: int
    valid_count: int
    invalid_count: int
    failure_codes: tuple[str, ...]


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _canonical_utc_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not value.endswith("Z"):
        return False
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return False
    return (
        parsed.utcoffset() == timedelta(0)
        and parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        == value
    )


def _validate_scan_inputs(
    *,
    adapter: object,
    source_spec: object,
    prior_checkpoint: object,
    confirm_bootstrap: object,
    fetch_page: object,
    observed_at: object,
    physical_request_count: object,
) -> None:
    if (
        not isinstance(adapter, KnuPublicBbsAdapter)
        or not isinstance(source_spec, IncrementalSourceSpec)
        or source_spec.board_id not in AUTHORIZED_BOARD_IDS
        or adapter.board_id != source_spec.board_id
        or not isinstance(source_spec.source_id, str)
        or not source_spec.source_id
        or source_spec.mode != "incremental"
        or source_spec.complete_list_snapshot is not False
        or not _positive_int(source_spec.page_size)
        or not _positive_int(source_spec.maximum_pages)
        or not _positive_int(source_spec.maximum_notices)
        or not _positive_int(source_spec.maximum_source_http_requests)
        or source_spec.maximum_source_http_requests < source_spec.maximum_pages
        or not _positive_int(source_spec.frontier_window_size)
        or source_spec.frontier_window_size < 3
        or not isinstance(confirm_bootstrap, bool)
        or not callable(fetch_page)
        or not _canonical_utc_timestamp(observed_at)
        or (
            physical_request_count is not None
            and not callable(physical_request_count)
        )
    ):
        raise IncrementalCollectionError("listing_scanner_invalid")
    if prior_checkpoint is not None and (
        not isinstance(prior_checkpoint, ListingCollectionCheckpoint)
        or prior_checkpoint.institution_id != AUTHORIZED_INSTITUTION_ID
        or prior_checkpoint.board_id != source_spec.board_id
        or prior_checkpoint.bootstrap_completed is not True
        or len(prior_checkpoint.frontier_notice_ids)
        != source_spec.frontier_window_size
    ):
        raise IncrementalCollectionError("listing_scanner_invalid")
    if prior_checkpoint is None and confirm_bootstrap is not True:
        raise IncrementalCollectionError("bootstrap_confirmation_required")


def _validate_page(
    page: object,
    *,
    board_id: str,
    page_index: int,
) -> str | None:
    if (
        not isinstance(page, ListPageResult)
        or page.board_id != board_id
        or page.page_index != page_index
        or not isinstance(page.items, tuple)
        or not isinstance(page.has_next_page, bool)
        or not isinstance(page.terminal_evidence, bool)
        or not isinstance(page.diagnostics, tuple)
        or any(not isinstance(code, str) or not code for code in page.diagnostics)
    ):
        return "pagination_invalid"
    if page.diagnostics:
        return "page_diagnostics"
    if page.has_next_page:
        if (
            not isinstance(page.next_page_index, int)
            or isinstance(page.next_page_index, bool)
            or page.next_page_index != page_index + 1
            or page.terminal_evidence
        ):
            return "pagination_invalid"
    elif page.next_page_index is not None or not page.terminal_evidence:
        return "pagination_invalid"
    return None


def _coarse_codes(codes: list[str], stop_reason: str) -> tuple[str, ...]:
    values = [*codes, stop_reason]
    return tuple(dict.fromkeys(values))


def scan_notice_listing_pages(
    *,
    adapter: KnuPublicBbsAdapter,
    source_spec: IncrementalSourceSpec,
    prior_checkpoint: ListingCollectionCheckpoint | None,
    confirm_bootstrap: bool,
    fetch_page: Callable[[int], ListPageResult],
    observed_at: str,
    physical_request_count: Callable[[], int] | None = None,
) -> ListingScanResult:
    """Collect only independently validated list rows within strict bounds."""

    _validate_scan_inputs(
        adapter=adapter,
        source_spec=source_spec,
        prior_checkpoint=prior_checkpoint,
        confirm_bootstrap=confirm_bootstrap,
        fetch_page=fetch_page,
        observed_at=observed_at,
        physical_request_count=physical_request_count,
    )
    bootstrap = prior_checkpoint is None
    prior_frontier = (
        frozenset()
        if prior_checkpoint is None
        else frozenset(prior_checkpoint.frontier_notice_ids)
    )
    listings: list[NoticeListing] = []
    listings_by_identity: dict[tuple[str, str, str], NoticeListing] = {}
    next_frontier_ids: list[str] = []
    invalid_count = 0
    pinned_count = 0
    non_pinned_count = 0
    page_count = 0
    failure_codes: list[str] = []
    known_frontier_encountered = False

    def current_physical_count() -> int:
        count = page_count if physical_request_count is None else physical_request_count()
        if (
            not isinstance(count, int)
            or isinstance(count, bool)
            or count < page_count
        ):
            raise IncrementalCollectionError("listing_scanner_invalid")
        return count

    def finish(
        state: Literal["clean", "partial", "failed"],
        stop_reason: str,
        *,
        checkpoint: ListingCheckpointUpdate | None = None,
    ) -> ListingScanResult:
        count = current_physical_count()
        if state != "clean":
            checkpoint = None
        return ListingScanResult(
            source_id=source_spec.source_id,
            board_id=source_spec.board_id,
            state=state,
            stop_reason=stop_reason,
            listings=tuple(listings),
            checkpoint_update=checkpoint,
            page_count=page_count,
            physical_request_count=count,
            valid_count=len(listings),
            invalid_count=invalid_count,
            failure_codes=(
                ()
                if state == "clean"
                else _coarse_codes(failure_codes, stop_reason)
            ),
        )

    def clean_finish(stop_reason: str) -> ListingScanResult:
        if invalid_count:
            return finish("partial", "invalid_rows")
        frontier = tuple(
            next_frontier_ids[:source_spec.frontier_window_size]
        )
        if len(frontier) != source_spec.frontier_window_size:
            return finish("failed" if not listings else "partial", "frontier_unavailable")
        update = ListingCheckpointUpdate(
            institution_id=AUTHORIZED_INSTITUTION_ID,
            board_id=source_spec.board_id,
            expected_generation=(
                None if prior_checkpoint is None else prior_checkpoint.generation
            ),
            next_frontier_notice_ids=frontier,
            bootstrap_completed=True,
            observed_at=observed_at,
        )
        return finish("clean", stop_reason, checkpoint=update)

    page_index = 1
    while True:
        try:
            page = fetch_page(page_index)
        except IncrementalCollectionError as error:
            failure_codes.append(error.code)
            return finish(
                "failed" if not listings else "partial",
                error.code,
            )
        page_count += 1

        page_error = _validate_page(
            page,
            board_id=source_spec.board_id,
            page_index=page_index,
        )
        if page_error is not None:
            failure_codes.append(page_error)
            return finish(
                "failed" if not listings else "partial",
                page_error,
            )
        if page_index == 1 and not page.items:
            return finish("failed", "empty_first_page")

        boundary_encountered = False
        bootstrap_configured_boundary_reached = False
        for item in page.items:
            try:
                payload = listing_payload_from_item(
                    adapter,
                    item,
                    observed_at=observed_at,
                )
                listing = validate_notice_listing(payload)
            except (IncrementalCollectionError, PublishedNoticeCalendarError) as error:
                invalid_count += 1
                failure_codes.append(error.code)
                continue

            identity = (
                listing.institution_id,
                listing.board_id,
                listing.notice_id,
            )
            existing = listings_by_identity.get(identity)
            if existing is not None:
                if existing != listing:
                    invalid_count += 1
                    failure_codes.append("duplicate_listing_conflict")
                    return finish("partial", "duplicate_listing_conflict")
                continue
            if item.pinned:
                if (
                    pinned_count
                    >= PERSONAL_CALENDAR_CONFIG.collection.maximum_pinned_notices
                ):
                    return finish("partial", "maximum_pinned_notices_reached")
            elif non_pinned_count >= source_spec.maximum_notices:
                return finish("partial", "maximum_notices_reached")

            listings_by_identity[identity] = listing
            listings.append(listing)
            if item.pinned:
                pinned_count += 1
            else:
                non_pinned_count += 1
                next_frontier_ids.append(listing.notice_id)
                if listing.notice_id in prior_frontier:
                    boundary_encountered = True
            if (
                bootstrap
                and non_pinned_count == source_spec.maximum_notices
                and len(next_frontier_ids) >= source_spec.frontier_window_size
            ):
                bootstrap_configured_boundary_reached = True
                break

        known_frontier_encountered = (
            known_frontier_encountered or boundary_encountered
        )

        physical_count = current_physical_count()
        if physical_count > source_spec.maximum_source_http_requests:
            return finish(
                "failed" if not listings else "partial",
                "maximum_source_http_requests_exceeded",
            )
        if bootstrap_configured_boundary_reached:
            return clean_finish("bootstrap_configured_boundary_reached")
        if (
            known_frontier_encountered
            and len(next_frontier_ids) >= source_spec.frontier_window_size
        ):
            return clean_finish("known_frontier_encountered")
        if not page.has_next_page:
            if bootstrap:
                return clean_finish("bootstrap_end_of_list")
            if known_frontier_encountered:
                return clean_finish("known_frontier_encountered")
            return finish("partial", "end_of_list_without_frontier")
        if page_count >= source_spec.maximum_pages:
            if bootstrap:
                return clean_finish("bootstrap_configured_boundary_reached")
            if known_frontier_encountered:
                return clean_finish("known_frontier_encountered")
            return finish("partial", "maximum_pages_reached")
        if physical_count >= source_spec.maximum_source_http_requests:
            return finish(
                "failed" if not listings else "partial",
                "maximum_source_http_requests_reached",
            )
        page_index = page.next_page_index


__all__ = ["ListingScanResult", "scan_notice_listing_pages"]
