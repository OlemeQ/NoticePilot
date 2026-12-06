"""Run-shared physical request accounting for Route S incremental scans."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from knu_incremental_contracts import (
    REGISTRY_V2_SCHEMA,
    SCAN_RECEIPT_V1_SCHEMA,
    DetailOutcome,
    IncrementalCollectionError,
    IncrementalSourceSpec,
    IncrementalSourceState,
    ListItem,
    ListPageResult,
    SourceScanResult,
    metadata_fingerprint,
)

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_BATCH_ID_RE = re.compile(r"batch-[0-9a-f]{64}")


@dataclass(slots=True)
class RequestBudget:
    run_limit: int
    run_used: int = 0
    source_limit: int = 0
    source_used: int = 0

    def begin_source(self, source_limit: int) -> None:
        if type(source_limit) is not int or source_limit <= 0:
            raise IncrementalCollectionError("request_budget_invalid")
        self.source_limit = source_limit
        self.source_used = 0

    def consume(self) -> None:
        if self.run_used >= self.run_limit:
            raise IncrementalCollectionError("maximum_run_http_requests_reached")
        if self.source_used >= self.source_limit:
            raise IncrementalCollectionError("maximum_source_http_requests_reached")
        self.run_used += 1
        self.source_used += 1


@dataclass(frozen=True, slots=True)
class ListPageEvidence:
    page_index: int
    parsed_row_count: int
    page_hash: str
    diagnostics: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ListScanPlan:
    source_spec: IncrementalSourceSpec
    prior_state_digest: str
    mode: Literal["bootstrap", "incremental"]
    state: Literal["clean", "partial", "failed"]
    stop_reason: str
    pages: tuple[ListPageEvidence, ...]
    listed_items: tuple[ListItem, ...]
    selected_items: tuple[ListItem, ...]
    pending_pst_sns: tuple[str, ...]
    prior_frontier_pst_sns: tuple[str, ...]
    next_frontier_pst_sns: tuple[str, ...]
    encountered_boundary_pst_sn: str | None
    boundary_encountered: bool
    diagnostics: tuple[str, ...]
    physical_request_count: int


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _page_hash(page: ListPageResult) -> str:
    return _canonical_hash(
        {
            "boardId": page.board_id,
            "pageIndex": page.page_index,
            "items": [
                {
                    "boardId": item.board_id,
                    "pstSn": item.pst_sn,
                    "detailUrl": item.detail_url,
                    "title": item.title,
                    "noticeNo": item.notice_no,
                    "campusLabel": item.campus_label,
                    "authorLabel": item.author_label,
                    "publishedAt": item.published_at,
                    "applicationPeriodStart": item.application_period_start,
                    "applicationPeriodEnd": item.application_period_end,
                    "views": item.views,
                    "pinned": item.pinned,
                    "parseSource": item.parse_source,
                    "listPosition": item.list_position,
                }
                for item in page.items
            ],
            "hasNextPage": page.has_next_page,
            "nextPageIndex": page.next_page_index,
            "terminalEvidence": page.terminal_evidence,
            "diagnostics": list(page.diagnostics),
        }
    )


def _append_diagnostic(diagnostics: list[str], code: str) -> None:
    if code not in diagnostics:
        diagnostics.append(code)


def _make_plan(
    *,
    source_spec: IncrementalSourceSpec,
    prior_state_digest: str,
    mode: Literal["bootstrap", "incremental"],
    state: Literal["clean", "partial", "failed"],
    stop_reason: str,
    pages: list[ListPageEvidence],
    listed_items: list[ListItem],
    selected_items: tuple[ListItem, ...],
    pending_pst_sns: tuple[str, ...],
    prior_frontier_pst_sns: tuple[str, ...],
    next_frontier_pst_sns: tuple[str, ...],
    encountered_boundary_pst_sn: str | None,
    diagnostics: list[str],
    physical_request_count: Callable[[], int] | None,
) -> ListScanPlan:
    request_count = (
        len(pages)
        if physical_request_count is None
        else physical_request_count()
    )
    if (
        type(request_count) is not int
        or request_count < len(pages)
    ):
        raise IncrementalCollectionError("scanner_invalid")
    return ListScanPlan(
        source_spec=source_spec,
        prior_state_digest=prior_state_digest,
        mode=mode,
        state=state,
        stop_reason=stop_reason,
        pages=tuple(pages),
        listed_items=tuple(listed_items),
        selected_items=selected_items,
        pending_pst_sns=pending_pst_sns,
        prior_frontier_pst_sns=prior_frontier_pst_sns,
        next_frontier_pst_sns=next_frontier_pst_sns,
        encountered_boundary_pst_sn=encountered_boundary_pst_sn,
        boundary_encountered=encountered_boundary_pst_sn is not None,
        diagnostics=tuple(diagnostics),
        physical_request_count=request_count,
    )


def _select_incremental_items(
    listed_items: list[ListItem],
    page_indexes: dict[str, int],
    prior_state: IncrementalSourceState,
    boundary_pst_sn: str | None,
) -> tuple[ListItem, ...]:
    known_pst_sns = (
        set(prior_state.source_notice_content_hashes)
        | set(prior_state.source_notice_observation_hashes)
        | set(prior_state.source_notice_metadata_fingerprints)
        | set(prior_state.frontier_pst_sns)
        | set(prior_state.pending_pst_sns)
    )
    boundary_index = next(
        (
            index
            for index, item in enumerate(listed_items)
            if item.pst_sn == boundary_pst_sn
        ),
        len(listed_items),
    )
    selected: list[ListItem] = []
    for index, item in enumerate(listed_items):
        prior_fingerprint = prior_state.source_notice_metadata_fingerprints.get(
            item.pst_sn
        )
        metadata_changed = (
            prior_fingerprint is not None
            and prior_fingerprint != metadata_fingerprint(item)
        )
        unseen_before_boundary = (
            item.pst_sn not in known_pst_sns and index < boundary_index
        )
        if (
            item.pinned
            or item.pst_sn in prior_state.pending_pst_sns
            or (page_indexes[item.pst_sn] == 1 and item.pst_sn in known_pst_sns)
            or metadata_changed
            or unseen_before_boundary
        ):
            selected.append(item)
    return tuple(selected)


def scan_list_pages(
    *,
    source_spec: IncrementalSourceSpec,
    prior_state: IncrementalSourceState | None,
    confirm_bootstrap: bool,
    fetch_page: Callable[[int], ListPageResult],
    physical_request_count: Callable[[], int] | None = None,
) -> ListScanPlan:
    if prior_state is not None and prior_state.board_id != source_spec.board_id:
        raise IncrementalCollectionError("scanner_invalid")

    bootstrap = prior_state is None or not prior_state.bootstrap_completed
    mode: Literal["bootstrap", "incremental"] = (
        "bootstrap" if bootstrap else "incremental"
    )
    if bootstrap and confirm_bootstrap is not True:
        raise IncrementalCollectionError("bootstrap_confirmation_required")

    prior_frontier = () if bootstrap else prior_state.frontier_pst_sns
    pending = () if bootstrap else prior_state.pending_pst_sns
    prior_state_digest = _canonical_hash(_state_value(prior_state))
    frontier_lookup = set(prior_frontier)
    pages: list[ListPageEvidence] = []
    listed_items: list[ListItem] = []
    page_indexes: dict[str, int] = {}
    seen_fingerprints: dict[str, str] = {}
    diagnostics: list[str] = []
    encountered_boundary: str | None = None
    page_index = 1

    while True:
        try:
            page = fetch_page(page_index)
        except IncrementalCollectionError as error:
            _append_diagnostic(diagnostics, error.code)
            return _make_plan(
                source_spec=source_spec,
                prior_state_digest=prior_state_digest,
                mode=mode,
                state="partial" if listed_items else "failed",
                stop_reason=error.code,
                pages=pages,
                listed_items=listed_items,
                selected_items=(
                    tuple(listed_items)
                    if bootstrap
                    else _select_incremental_items(
                        listed_items,
                        page_indexes,
                        prior_state,
                        encountered_boundary,
                    )
                ),
                pending_pst_sns=pending,
                prior_frontier_pst_sns=prior_frontier,
                next_frontier_pst_sns=prior_frontier,
                encountered_boundary_pst_sn=encountered_boundary,
                diagnostics=diagnostics,
                physical_request_count=physical_request_count,
            )

        if (
            not isinstance(page, ListPageResult)
            or page.board_id != source_spec.board_id
            or page.page_index != page_index
            or page.has_next_page != (page.next_page_index is not None)
            or not isinstance(page.terminal_evidence, bool)
            or (
                page.next_page_index is not None
                and (
                    page.next_page_index != page_index + 1
                    or page.terminal_evidence
                )
            )
            or (
                page.next_page_index is None
                and not page.terminal_evidence
            )
        ):
            _append_diagnostic(diagnostics, "pagination_invalid")
            return _make_plan(
                source_spec=source_spec,
                prior_state_digest=prior_state_digest,
                mode=mode,
                state="partial" if listed_items else "failed",
                stop_reason="pagination_invalid",
                pages=pages,
                listed_items=listed_items,
                selected_items=(
                    tuple(listed_items)
                    if bootstrap
                    else _select_incremental_items(
                        listed_items,
                        page_indexes,
                        prior_state,
                        encountered_boundary,
                    )
                ),
                pending_pst_sns=pending,
                prior_frontier_pst_sns=prior_frontier,
                next_frontier_pst_sns=prior_frontier,
                encountered_boundary_pst_sn=encountered_boundary,
                diagnostics=diagnostics,
                physical_request_count=physical_request_count,
            )

        pages.append(
            ListPageEvidence(
                page_index=page.page_index,
                parsed_row_count=len(page.items),
                page_hash=_page_hash(page),
                diagnostics=page.diagnostics,
            )
        )
        for diagnostic in page.diagnostics:
            _append_diagnostic(diagnostics, diagnostic)

        if bootstrap and page.page_index == 1 and not page.items:
            return _make_plan(
                source_spec=source_spec,
                prior_state_digest=prior_state_digest,
                mode=mode,
                state="failed",
                stop_reason="bootstrap_empty",
                pages=pages,
                listed_items=listed_items,
                selected_items=(),
                pending_pst_sns=pending,
                prior_frontier_pst_sns=prior_frontier,
                next_frontier_pst_sns=(),
                encountered_boundary_pst_sn=None,
                diagnostics=diagnostics,
                physical_request_count=physical_request_count,
            )

        notice_limit_reached = False
        duplicate_conflict = False
        for item in page.items:
            fingerprint = metadata_fingerprint(item)
            prior_fingerprint = seen_fingerprints.get(item.pst_sn)
            if prior_fingerprint is not None:
                if prior_fingerprint != fingerprint:
                    _append_diagnostic(
                        diagnostics,
                        "duplicate_metadata_conflict",
                    )
                    duplicate_conflict = True
                elif not item.pinned:
                    _append_diagnostic(diagnostics, "duplicate_row_repeated")
                continue

            if len(listed_items) >= source_spec.maximum_notices:
                notice_limit_reached = True
                break

            seen_fingerprints[item.pst_sn] = fingerprint
            listed_items.append(item)
            page_indexes[item.pst_sn] = page.page_index
            if (
                not bootstrap
                and encountered_boundary is None
                and not item.pinned
                and item.pst_sn in frontier_lookup
            ):
                encountered_boundary = item.pst_sn

        selected_items = (
            tuple(listed_items)
            if bootstrap
            else _select_incremental_items(
                listed_items,
                page_indexes,
                prior_state,
                encountered_boundary,
            )
        )

        if duplicate_conflict:
            return _make_plan(
                source_spec=source_spec,
                prior_state_digest=prior_state_digest,
                mode=mode,
                state="partial",
                stop_reason="duplicate_metadata_conflict",
                pages=pages,
                listed_items=listed_items,
                selected_items=selected_items,
                pending_pst_sns=pending,
                prior_frontier_pst_sns=prior_frontier,
                next_frontier_pst_sns=prior_frontier,
                encountered_boundary_pst_sn=encountered_boundary,
                diagnostics=diagnostics,
                physical_request_count=physical_request_count,
            )

        if notice_limit_reached:
            return _make_plan(
                source_spec=source_spec,
                prior_state_digest=prior_state_digest,
                mode=mode,
                state="partial",
                stop_reason="maximum_notices_reached",
                pages=pages,
                listed_items=listed_items,
                selected_items=selected_items,
                pending_pst_sns=pending,
                prior_frontier_pst_sns=prior_frontier,
                next_frontier_pst_sns=prior_frontier,
                encountered_boundary_pst_sn=encountered_boundary,
                diagnostics=diagnostics,
                physical_request_count=physical_request_count,
            )

        if not bootstrap and encountered_boundary is not None:
            next_frontier = tuple(
                item.pst_sn
                for item in listed_items
                if not item.pinned
            )[: source_spec.frontier_window_size]
            return _make_plan(
                source_spec=source_spec,
                prior_state_digest=prior_state_digest,
                mode=mode,
                state="clean",
                stop_reason="known_frontier_encountered",
                pages=pages,
                listed_items=listed_items,
                selected_items=selected_items,
                pending_pst_sns=pending,
                prior_frontier_pst_sns=prior_frontier,
                next_frontier_pst_sns=next_frontier,
                encountered_boundary_pst_sn=encountered_boundary,
                diagnostics=diagnostics,
                physical_request_count=physical_request_count,
            )

        if not page.has_next_page:
            if bootstrap:
                non_pinned_pst_sns = tuple(
                    item.pst_sn for item in listed_items if not item.pinned
                )
                if not non_pinned_pst_sns:
                    return _make_plan(
                        source_spec=source_spec,
                        prior_state_digest=prior_state_digest,
                        mode=mode,
                        state="failed",
                        stop_reason="bootstrap_empty",
                        pages=pages,
                        listed_items=listed_items,
                        selected_items=selected_items,
                        pending_pst_sns=pending,
                        prior_frontier_pst_sns=prior_frontier,
                        next_frontier_pst_sns=(),
                        encountered_boundary_pst_sn=None,
                        diagnostics=diagnostics,
                        physical_request_count=physical_request_count,
                    )
                return _make_plan(
                    source_spec=source_spec,
                    prior_state_digest=prior_state_digest,
                    mode=mode,
                    state="clean",
                    stop_reason="bootstrap_coverage_start_established",
                    pages=pages,
                    listed_items=listed_items,
                    selected_items=selected_items,
                    pending_pst_sns=pending,
                    prior_frontier_pst_sns=(),
                    next_frontier_pst_sns=non_pinned_pst_sns[
                        : source_spec.frontier_window_size
                    ],
                    encountered_boundary_pst_sn=None,
                    diagnostics=diagnostics,
                    physical_request_count=physical_request_count,
                )
            return _make_plan(
                source_spec=source_spec,
                prior_state_digest=prior_state_digest,
                mode=mode,
                state="partial",
                stop_reason="end_of_list",
                pages=pages,
                listed_items=listed_items,
                selected_items=selected_items,
                pending_pst_sns=pending,
                prior_frontier_pst_sns=prior_frontier,
                next_frontier_pst_sns=prior_frontier,
                encountered_boundary_pst_sn=None,
                diagnostics=diagnostics,
                physical_request_count=physical_request_count,
            )

        if len(pages) >= source_spec.maximum_pages:
            return _make_plan(
                source_spec=source_spec,
                prior_state_digest=prior_state_digest,
                mode=mode,
                state="partial",
                stop_reason="maximum_pages_reached",
                pages=pages,
                listed_items=listed_items,
                selected_items=selected_items,
                pending_pst_sns=pending,
                prior_frontier_pst_sns=prior_frontier,
                next_frontier_pst_sns=prior_frontier,
                encountered_boundary_pst_sn=encountered_boundary,
                diagnostics=diagnostics,
                physical_request_count=physical_request_count,
            )

        page_index = page.next_page_index


def _source_config(source_spec: IncrementalSourceSpec) -> dict[str, object]:
    return {
        "sourceId": source_spec.source_id,
        "boardId": source_spec.board_id,
        "mode": source_spec.mode,
        "completeListSnapshot": source_spec.complete_list_snapshot,
        "pageSize": source_spec.page_size,
        "maximumPages": source_spec.maximum_pages,
        "maximumNotices": source_spec.maximum_notices,
        "maximumSourceHttpRequests": source_spec.maximum_source_http_requests,
        "frontierWindowSize": source_spec.frontier_window_size,
    }


def _state_value(state: IncrementalSourceState | None) -> object:
    if state is None:
        return None
    return {
        "boardId": state.board_id,
        "bootstrapCompleted": state.bootstrap_completed,
        "coverageStartPstSn": state.coverage_start_pst_sn,
        "frontierPstSns": list(state.frontier_pst_sns),
        "pendingPstSns": list(state.pending_pst_sns),
        "sourceNoticeContentHashes": state.source_notice_content_hashes,
        "sourceNoticeObservationHashes": state.source_notice_observation_hashes,
        "sourceNoticeMetadataFingerprints": state.source_notice_metadata_fingerprints,
        "lastCleanBatchId": state.last_clean_batch_id,
        "lastSuccessfulBatchId": state.last_successful_batch_id,
        "lastScanCompletedAt": state.last_scan_completed_at,
        "lastScanPageCount": state.last_scan_page_count,
    }


def _valid_timestamp(value: str) -> bool:
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except (TypeError, ValueError):
        return False


def _validate_outcomes(
    plan: ListScanPlan,
    outcomes: tuple[DetailOutcome, ...],
) -> dict[str, DetailOutcome]:
    if not isinstance(outcomes, tuple):
        raise IncrementalCollectionError("detail_outcomes_invalid")
    selected = {item.pst_sn for item in plan.selected_items}
    by_pst_sn: dict[str, DetailOutcome] = {}
    for outcome in outcomes:
        if (
            not isinstance(outcome, DetailOutcome)
            or outcome.pst_sn not in selected
            or outcome.pst_sn in by_pst_sn
        ):
            raise IncrementalCollectionError("detail_outcomes_invalid")
        if outcome.state == "normalized":
            if (
                not isinstance(outcome.content_hash, str)
                or _SHA256_RE.fullmatch(outcome.content_hash) is None
                or not isinstance(outcome.observation_hash, str)
                or _SHA256_RE.fullmatch(outcome.observation_hash) is None
                or outcome.failure_code is not None
            ):
                raise IncrementalCollectionError("detail_outcomes_invalid")
        elif outcome.state == "failed":
            if (
                outcome.content_hash is not None
                or outcome.observation_hash is not None
                or not isinstance(outcome.failure_code, str)
                or not outcome.failure_code
            ):
                raise IncrementalCollectionError("detail_outcomes_invalid")
        else:
            raise IncrementalCollectionError("detail_outcomes_invalid")
        by_pst_sn[outcome.pst_sn] = outcome
    return by_pst_sn


def _dedupe(values: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


def finalize_source_scan(
    plan: ListScanPlan,
    outcomes: tuple[DetailOutcome, ...],
    prior_state: IncrementalSourceState | None,
    batch_id: str,
    completed_at: str,
    *,
    registry_schema: str,
    maximum_run_http_requests: int,
) -> tuple[SourceScanResult, IncrementalSourceState | None]:
    if (
        not isinstance(plan, ListScanPlan)
        or (prior_state is not None and prior_state.board_id != plan.source_spec.board_id)
        or plan.prior_state_digest != _canonical_hash(_state_value(prior_state))
        or not isinstance(batch_id, str)
        or _BATCH_ID_RE.fullmatch(batch_id) is None
        or not isinstance(completed_at, str)
        or not _valid_timestamp(completed_at)
        or registry_schema != REGISTRY_V2_SCHEMA
        or type(maximum_run_http_requests) is not int
        or (
            maximum_run_http_requests
            < plan.source_spec.maximum_source_http_requests
        )
    ):
        raise IncrementalCollectionError("source_finalization_invalid")

    by_pst_sn = _validate_outcomes(plan, outcomes)
    selected_pst_sns = tuple(item.pst_sn for item in plan.selected_items)
    normalized: list[DetailOutcome] = []
    failed_pst_sns: list[str] = []
    failure_codes = [] if plan.state == "clean" else [plan.stop_reason]
    for pst_sn in selected_pst_sns:
        outcome = by_pst_sn.get(pst_sn)
        if outcome is None:
            failed_pst_sns.append(pst_sn)
            failure_codes.append("detail_outcome_missing")
        elif outcome.state == "failed":
            failed_pst_sns.append(pst_sn)
            failure_codes.append(outcome.failure_code or "detail_unavailable")
        else:
            normalized.append(outcome)

    if plan.state == "failed" or (selected_pst_sns and not normalized):
        result_state: Literal["clean", "partial", "failed"] = "failed"
    elif plan.state == "partial" or failed_pst_sns:
        result_state = "partial"
    else:
        result_state = "clean"

    failure_codes_tuple = _dedupe(failure_codes)
    stop_reason = (
        "detail_failures"
        if plan.state == "clean" and failed_pst_sns
        else plan.stop_reason
    )

    prior_content = (
        {} if prior_state is None else prior_state.source_notice_content_hashes
    )
    prior_observation = (
        {} if prior_state is None else prior_state.source_notice_observation_hashes
    )
    observed_new: list[str] = []
    observed_changed: list[str] = []
    observed_unchanged: list[str] = []
    for outcome in normalized:
        if (
            outcome.pst_sn not in prior_content
            or outcome.pst_sn not in prior_observation
        ):
            observed_new.append(outcome.pst_sn)
        elif (
            prior_content[outcome.pst_sn] != outcome.content_hash
            or prior_observation[outcome.pst_sn] != outcome.observation_hash
        ):
            observed_changed.append(outcome.pst_sn)
        else:
            observed_unchanged.append(outcome.pst_sn)

    normalized_pst_sns = tuple(outcome.pst_sn for outcome in normalized)
    content_hashes = {
        outcome.pst_sn: outcome.content_hash
        for outcome in normalized
        if outcome.content_hash is not None
    }
    observation_hashes = {
        outcome.pst_sn: outcome.observation_hash
        for outcome in normalized
        if outcome.observation_hash is not None
    }
    item_by_pst_sn = {item.pst_sn: item for item in plan.selected_items}
    fingerprints = {
        pst_sn: metadata_fingerprint(item_by_pst_sn[pst_sn])
        for pst_sn in normalized_pst_sns
    }

    if result_state == "failed":
        next_state = prior_state
        pending_pst_sns = (
            () if prior_state is None else prior_state.pending_pst_sns
        )
        next_frontier = (
            () if prior_state is None else prior_state.frontier_pst_sns
        )
    else:
        current_pending = (
            list(plan.pending_pst_sns)
            if prior_state is None
            else list(prior_state.pending_pst_sns)
        )
        successful = set(normalized_pst_sns)
        pending_pst_sns = _dedupe(
            [pst_sn for pst_sn in current_pending if pst_sn not in successful]
            + failed_pst_sns
        )
        base_content = {} if prior_state is None else dict(prior_content)
        base_observation = (
            {} if prior_state is None else dict(prior_observation)
        )
        base_fingerprints = (
            {}
            if prior_state is None
            else dict(prior_state.source_notice_metadata_fingerprints)
        )
        base_content.update(content_hashes)
        base_observation.update(observation_hashes)
        base_fingerprints.update(fingerprints)

        clean = result_state == "clean"
        bootstrap_clean = clean and plan.mode == "bootstrap"
        next_frontier = (
            plan.next_frontier_pst_sns
            if clean
            else (() if prior_state is None else prior_state.frontier_pst_sns)
        )
        coverage_start = (
            next(
                (
                    item.pst_sn
                    for item in reversed(plan.listed_items)
                    if not item.pinned
                ),
                None,
            )
            if bootstrap_clean
            else (None if prior_state is None else prior_state.coverage_start_pst_sn)
        )
        next_state = IncrementalSourceState(
            board_id=plan.source_spec.board_id,
            bootstrap_completed=(
                bootstrap_clean
                or (prior_state is not None and prior_state.bootstrap_completed)
            ),
            coverage_start_pst_sn=coverage_start,
            frontier_pst_sns=next_frontier,
            pending_pst_sns=pending_pst_sns,
            source_notice_content_hashes=base_content,
            source_notice_observation_hashes=base_observation,
            source_notice_metadata_fingerprints=base_fingerprints,
            last_clean_batch_id=(
                batch_id
                if clean
                else (None if prior_state is None else prior_state.last_clean_batch_id)
            ),
            last_successful_batch_id=(
                batch_id
                if clean or normalized
                else (
                    None
                    if prior_state is None
                    else prior_state.last_successful_batch_id
                )
            ),
            last_scan_completed_at=(
                completed_at
                if clean or normalized
                else (
                    None
                    if prior_state is None
                    else prior_state.last_scan_completed_at
                )
            ),
            last_scan_page_count=(
                len(plan.pages)
                if clean or normalized
                else (
                    max(1, len(plan.pages))
                    if prior_state is None
                    else prior_state.last_scan_page_count
                )
            ),
        )

    source_config = _source_config(plan.source_spec)
    receipt: dict[str, object] = {
        "schemaVersion": SCAN_RECEIPT_V1_SCHEMA,
        "registrySchemaVersion": registry_schema,
        "sourceId": plan.source_spec.source_id,
        "boardId": plan.source_spec.board_id,
        "mode": plan.mode,
        "state": result_state,
        "registrySourceConfig": source_config,
        "registrySourceConfigHash": _canonical_hash(source_config),
        "priorCheckpointDigest": plan.prior_state_digest,
        "limits": {
            "pageSize": plan.source_spec.page_size,
            "maximumPages": plan.source_spec.maximum_pages,
            "maximumNotices": plan.source_spec.maximum_notices,
            "maximumSourceHttpRequests": (
                plan.source_spec.maximum_source_http_requests
            ),
            "maximumRunHttpRequests": maximum_run_http_requests,
            "frontierWindowSize": plan.source_spec.frontier_window_size,
        },
        "physicalRequestCount": plan.physical_request_count,
        "orderedPageHashes": [page.page_hash for page in plan.pages],
        "listedPstSns": [item.pst_sn for item in plan.listed_items],
        "selectedPstSns": list(selected_pst_sns),
        "normalizedPstSns": list(normalized_pst_sns),
        "pendingPstSns": list(pending_pst_sns),
        "priorFrontierPstSns": list(plan.prior_frontier_pst_sns),
        "nextFrontierPstSns": list(next_frontier),
        "contentHashes": content_hashes,
        "observationHashes": observation_hashes,
        "metadataFingerprints": fingerprints,
        "observedNewPstSns": observed_new,
        "observedChangedPstSns": observed_changed,
        "observedUnchangedRevalidatedPstSns": observed_unchanged,
        "stopReason": stop_reason,
        "failureCodes": list(failure_codes_tuple),
        "batchId": batch_id,
        "completedAt": completed_at,
    }
    result = SourceScanResult(
        source_id=plan.source_spec.source_id,
        board_id=plan.source_spec.board_id,
        mode=plan.mode,
        state=result_state,
        stop_reason=stop_reason,
        page_count=len(plan.pages),
        physical_request_count=plan.physical_request_count,
        listed_pst_sns=tuple(item.pst_sn for item in plan.listed_items),
        selected_pst_sns=selected_pst_sns,
        pending_pst_sns=pending_pst_sns,
        prior_frontier_pst_sns=plan.prior_frontier_pst_sns,
        next_frontier_pst_sns=next_frontier,
        encountered_boundary_pst_sn=plan.encountered_boundary_pst_sn,
        boundary_encountered=plan.boundary_encountered,
        failure_codes=failure_codes_tuple,
        normalized_pst_sns=normalized_pst_sns,
        observed_new_pst_sns=tuple(observed_new),
        observed_changed_pst_sns=tuple(observed_changed),
        observed_unchanged_revalidated_pst_sns=tuple(observed_unchanged),
        content_hashes=content_hashes,
        observation_hashes=observation_hashes,
        metadata_fingerprints=fingerprints,
        receipt=receipt,
        receipt_hash=_canonical_hash(receipt),
    )
    return result, next_state
