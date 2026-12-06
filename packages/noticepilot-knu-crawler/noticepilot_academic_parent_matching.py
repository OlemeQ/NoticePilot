"""Pure, fail-closed matching of an academic live-source item to parent rows.

This module has no persistence, activation, feed, or parser side effects.  It
uses the verified parent document for academic-year membership and only source
native title/date fields from a live capture item.  In particular, values such
as ``academicYear`` or ``semanticEventCode`` carried by a parser are ignored.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import Any, Literal, Mapping
from urllib.parse import parse_qs, urlparse

from noticepilot_academic_live_source_registry import EXPECTED_SOURCES, INSTITUTION_ID
from noticepilot_academic_parent_schedule import (
    AcademicParentScheduleValidationError,
    load_academic_parent_schedule,
)
from noticepilot_academic_term_bundle_policy import evaluate_academic_term_bundle


MatchStatus = Literal[
    "exact_match",
    "strict_extension_match",
    "live_correction_match",
    "unresolved",
    "ambiguous",
    "scope_conflict",
    "semantic_conflict",
    "insufficient_bundle_evidence",
]
ReviewState = Literal["auto_confirmed", "requires_review"]
PublicationState = Literal[
    "published_official_url",
    "published_safe_list_fallback",
    "withheld",
    "absent",
]

_CORRECTION_MARKERS = ("정정", "변경", "수정", "취소")
_SEPARATOR_RE = re.compile(r"[\-‐‑‒–—―·/\\|]+")
_WHITESPACE_RE = re.compile(r"\s+")
_CAPTURE_ITEM_ID_RE = re.compile(r"^accliveitem_[0-9a-f]{32}$")
_PST_SN_RE = re.compile(r"^[0-9]+$")
# These aliases are deliberately finite and reviewable.  The normalizer does
# not remove arbitrary Korean/Latin characters or infer equivalence.
_TITLE_ALIASES = {
    "1학기 수강 신청": "1학기 수강신청",
    "2학기 수강 신청": "2학기 수강신청",
}


@dataclass(frozen=True)
class AcademicParentMatchResult:
    """A deterministic QRS parent-match decision with source provenance."""

    status: MatchStatus
    capture_item_identity: str | None
    parent_document_id: str | None
    parent_row_id: str | None
    academic_year: int | None
    academic_scope_id: str | None
    primary_term: str | None
    subscription_bundle: str | None
    operational_title: str | None
    operational_start: str | None
    operational_end: str | None
    review_state: ReviewState
    auto_activation_eligible: bool
    publication_state: PublicationState
    representative_url: str | None
    warnings: tuple[str, ...]
    evidence: Mapping[str, Any]


def normalize_academic_title(value: object) -> str | None:
    """Conservatively normalize presentation-only title differences.

    NFKC, trim, whitespace, and explicit separators are normalized.  Material
    token deletion, substring matching, fuzzy matching, and semantic inference
    are intentionally absent.
    """
    if not isinstance(value, str):
        return None
    normalized = unicodedata.normalize("NFKC", value).strip()
    if not normalized:
        return None
    normalized = _SEPARATOR_RE.sub(" ", normalized)
    normalized = _WHITESPACE_RE.sub(" ", normalized).strip()
    return _TITLE_ALIASES.get(normalized, normalized)


def _source_text(item: Mapping[str, Any], key: str) -> str | None:
    value = item.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _source_record(item: Mapping[str, Any]) -> Mapping[str, Any] | None:
    source = item.get("sourceRecord")
    return source if isinstance(source, Mapping) else None


def _iso_date(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _source_native_schedule(item: Mapping[str, Any]) -> tuple[str | None, str | None, str | None]:
    source = _source_record(item)
    if source is None:
        return None, None, None
    title = source.get("ttl")
    start = source.get("etc1Cn")
    end = source.get("etc3Cn")
    return (
        title.strip() if isinstance(title, str) and title.strip() else None,
        _iso_date(start),
        _iso_date(end),
    )


def _source_evidence(item: Mapping[str, Any]) -> dict[str, Any]:
    """Keep source identity only; do not surface parser classifications."""
    return {
        "captureItemIdentity": _source_text(item, "captureItemIdentity"),
        "institutionId": _source_text(item, "institutionId"),
        "boardId": _source_text(item, "boardId"),
        "pstSn": _source_text(item, "pstSn"),
        "academicScopeId": _source_text(item, "academicScopeId"),
        "sourceUrl": item.get("sourceUrl") if isinstance(item.get("sourceUrl"), str) else None,
    }


def _publication_for_url(board_id: str | None, pst_sn: str | None, source_url: object) -> tuple[PublicationState, str | None, tuple[str, ...]]:
    if source_url is None or source_url == "":
        return "absent", None, ("source_url_absent",)
    if not isinstance(source_url, str) or board_id not in EXPECTED_SOURCES:
        return "withheld", None, ("unsafe_source_url",)
    scope, list_url = EXPECTED_SOURCES[board_id]
    del scope
    parsed = urlparse(source_url)
    if parsed.scheme != "https" or parsed.netloc != "www.kangwon.ac.kr":
        return "withheld", None, ("unsafe_source_url",)
    if source_url == list_url:
        return "published_safe_list_fallback", list_url, ()
    detail_path = f"/ko/bbs/{board_id}/detail.do"
    query = parse_qs(parsed.query, keep_blank_values=True)
    if (
        parsed.path == detail_path
        and parsed.params == ""
        and parsed.fragment == ""
        and set(query) == {"pstSn"}
        and len(query["pstSn"]) == 1
        and pst_sn is not None
        and query["pstSn"][0] == pst_sn
        and pst_sn.isdigit()
    ):
        return "published_official_url", source_url, ()
    return "withheld", None, ("unsafe_source_url",)


def _unique_warnings(*groups: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for group in groups:
        for value in group:
            if value not in seen:
                seen.add(value)
                result.append(value)
    return tuple(result)


def _freeze_evidence(value: Any) -> Any:
    """Deep-copy and freeze evidence so it cannot mutate caller-owned input."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_evidence(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_evidence(item) for item in value)
    if isinstance(value, set):
        return frozenset(_freeze_evidence(item) for item in value)
    return value


def _result(
    *,
    status: MatchStatus,
    item: Mapping[str, Any],
    title: str | None,
    start: str | None,
    end: str | None,
    board_scope: str | None,
    publication: tuple[PublicationState, str | None, tuple[str, ...]],
    parent_document: Mapping[str, Any] | None = None,
    parent_row: Mapping[str, Any] | None = None,
    term: Mapping[str, Any] | None = None,
    warnings: tuple[str, ...] = (),
) -> AcademicParentMatchResult:
    publication_state, representative_url, url_warnings = publication
    eligible_statuses = {"exact_match", "strict_extension_match"}
    term_resolved = term is not None and term.get("status") == "resolved"
    term_auto_eligible = term_resolved and term.get("autoActivationEligible") is True
    eligible = status in eligible_statuses and term_auto_eligible and publication_state in {
        "published_official_url", "published_safe_list_fallback",
    }
    review_state: ReviewState = "auto_confirmed" if eligible else "requires_review"
    # Parent-document membership is meaningful only when one specific parent
    # row is selected.  A merely available schedule cannot assign a cohort.
    selected_document = parent_document if parent_row is not None else None
    parent_document_id = selected_document.get("parentDocumentId") if selected_document else None
    academic_year = selected_document.get("academicYear") if selected_document else None
    return AcademicParentMatchResult(
        status=status,
        capture_item_identity=_source_text(item, "captureItemIdentity"),
        parent_document_id=parent_document_id if isinstance(parent_document_id, str) else None,
        parent_row_id=parent_row.get("parentRowId") if parent_row and isinstance(parent_row.get("parentRowId"), str) else None,
        academic_year=academic_year if isinstance(academic_year, int) and not isinstance(academic_year, bool) else None,
        academic_scope_id=board_scope,
        primary_term=term.get("primaryTerm") if term_resolved and isinstance(term.get("primaryTerm"), str) else None,
        subscription_bundle=term.get("subscriptionBundle") if term_resolved and isinstance(term.get("subscriptionBundle"), str) else None,
        operational_title=title,
        operational_start=start,
        operational_end=end,
        review_state=review_state,
        auto_activation_eligible=eligible,
        publication_state=publication_state,
        representative_url=representative_url,
        warnings=_unique_warnings(warnings, url_warnings),
        evidence=_freeze_evidence({
            "captureItem": _source_evidence(item),
            "parentDocument": dict(selected_document) if selected_document else None,
            "parentRow": dict(parent_row) if parent_row else None,
            "termBundle": dict(term) if term else None,
        }),
    )


def _semantic_outcome(rows: list[Mapping[str, Any]]) -> MatchStatus:
    semantic_sets = {
        (row["semanticEventCode"], row["academicPhase"], tuple(row["termEvidence"]))
        for row in rows
    }
    return "semantic_conflict" if len(semantic_sets) > 1 else "ambiguous"


def match_academic_capture_item(
    *,
    capture_item: Mapping[str, Any],
    parent_schedule: Mapping[str, Any],
    term_bundle_policy: Mapping[str, Any],
) -> AcademicParentMatchResult:
    """Match one persisted source item without inferring year or semantics.

    Invalid or incomplete source evidence produces a normal, ineligible result;
    no normal matching outcome is represented by an exception.
    """
    item = capture_item if isinstance(capture_item, Mapping) else {}
    title, start, end = _source_native_schedule(item)
    board_id = _source_text(item, "boardId")
    pst_sn = _source_text(item, "pstSn")
    capture_item_identity = _source_text(item, "captureItemIdentity")
    source_scope = _source_text(item, "academicScopeId")
    expected = EXPECTED_SOURCES.get(board_id or "")
    board_scope = expected[0] if expected else None
    publication = _publication_for_url(board_id, pst_sn, item.get("sourceUrl"))
    if expected is None or _source_text(item, "institutionId") != INSTITUTION_ID or source_scope != board_scope:
        return _result(
            status="scope_conflict", item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, warnings=("board_scope_conflict",),
        )
    if not (
        capture_item_identity is not None
        and _CAPTURE_ITEM_ID_RE.fullmatch(capture_item_identity)
        and pst_sn is not None
        and _PST_SN_RE.fullmatch(pst_sn)
    ):
        return _result(
            status="unresolved", item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication,
            warnings=("missing_or_invalid_persisted_capture_identity",),
        )
    if title is None or start is None or end is None or end < start:
        return _result(
            status="unresolved", item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, warnings=("incomplete_source_schedule_evidence",),
        )
    try:
        schedule = load_academic_parent_schedule(parent_schedule)
    except AcademicParentScheduleValidationError:
        return _result(
            status="unresolved", item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, warnings=("invalid_parent_schedule_evidence",),
        )
    parent_document = schedule["parentDocument"]
    normalized_title = normalize_academic_title(title)
    if normalized_title is None:
        return _result(
            status="unresolved", item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, parent_document=parent_document,
            warnings=("incomplete_source_schedule_evidence",),
        )
    title_rows = [row for row in schedule["rows"] if normalize_academic_title(row["normalizedTitle"]) == normalized_title]
    correction_marked = any(marker in normalized_title for marker in _CORRECTION_MARKERS)
    exact_rows = [row for row in title_rows if row["normalizedStart"] == start and row["normalizedEnd"] == end]
    date_rows = [row for row in schedule["rows"] if row["normalizedStart"] == start and row["normalizedEnd"] == end]

    def correction_result(row: Mapping[str, Any] | None = None) -> AcademicParentMatchResult:
        term = evaluate_academic_term_bundle(term_bundle_policy, row) if row is not None else None
        return _result(
            status="live_correction_match", item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, parent_document=parent_document,
            parent_row=row, term=term, warnings=("live_correction_requires_review",),
        )

    if len(exact_rows) > 1:
        return _result(
            status=_semantic_outcome(exact_rows), item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, parent_document=parent_document,
            warnings=("multiple_parent_rows",),
        )
    if len(exact_rows) == 1 and not correction_marked:
        row = exact_rows[0]
        term = evaluate_academic_term_bundle(term_bundle_policy, row)
        if term["status"] != "resolved" or term.get("autoActivationEligible") is not True:
            return _result(
                status="insufficient_bundle_evidence", item=item, title=title, start=start, end=end,
                board_scope=board_scope, publication=publication, parent_document=parent_document,
                parent_row=row, term=term, warnings=("insufficient_term_bundle_evidence",),
            )
        return _result(
            status="exact_match", item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, parent_document=parent_document,
            parent_row=row, term=term,
        )
    if len(exact_rows) == 1:
        return correction_result(exact_rows[0])
    start_rows = [row for row in title_rows if row["normalizedStart"] == start]
    if len(start_rows) > 1:
        return _result(
            status=_semantic_outcome(start_rows), item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, parent_document=parent_document,
            warnings=("multiple_parent_rows",),
        )
    if len(title_rows) > 1 and not start_rows:
        return _result(
            status="ambiguous", item=item, title=title, start=start, end=end,
            board_scope=board_scope, publication=publication, parent_document=parent_document,
            warnings=("multiple_parent_rows",),
        )
    if correction_marked or title_rows or start_rows:
        if len(start_rows) == 1 and end > start_rows[0]["normalizedEnd"] and not correction_marked:
            row = start_rows[0]
            term = evaluate_academic_term_bundle(term_bundle_policy, row)
            if term["status"] != "resolved" or term.get("autoActivationEligible") is not True:
                return _result(
                    status="insufficient_bundle_evidence", item=item, title=title, start=start, end=end,
                    board_scope=board_scope, publication=publication, parent_document=parent_document,
                    parent_row=row, term=term, warnings=("insufficient_term_bundle_evidence",),
                )
            return _result(
                status="strict_extension_match", item=item, title=title, start=start, end=end,
                board_scope=board_scope, publication=publication, parent_document=parent_document,
                parent_row=row, term=term, warnings=("parent_schedule_end_extended",),
            )
        if len(start_rows) == 1:
            return correction_result(start_rows[0])
        if len(title_rows) == 1:
            return correction_result(title_rows[0])
        if len(date_rows) == 1:
            return correction_result(date_rows[0])
        return correction_result()
    if len(date_rows) == 1:
        return correction_result(date_rows[0])
    return _result(
        status="unresolved", item=item, title=title, start=start, end=end,
        board_scope=board_scope, publication=publication, parent_document=parent_document,
        warnings=("no_parent_row_match",),
    )


__all__ = ["AcademicParentMatchResult", "MatchStatus", "match_academic_capture_item", "normalize_academic_title"]
