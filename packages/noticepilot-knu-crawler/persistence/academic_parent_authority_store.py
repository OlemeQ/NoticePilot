"""Strict contracts for immutable academic parent authority and bindings."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, Protocol
from urllib.parse import parse_qs, urlparse

from noticepilot_academic_parent_matching import AcademicParentMatchResult
from noticepilot_academic_parent_schedule import (
    AcademicParentScheduleValidationError,
    load_academic_parent_schedule,
)
from noticepilot_postgres_persistence import canonical_sha256


_BINDING_STATUSES = frozenset({
    "exact_match",
    "strict_extension_match",
    "live_correction_match",
    "unresolved",
    "ambiguous",
    "scope_conflict",
    "semantic_conflict",
    "insufficient_bundle_evidence",
})
_APPROVED_STATUSES = frozenset({"exact_match", "strict_extension_match"})
_SCOPES = {"714": "chuncheon_samcheok", "873": "gangneung_wonju"}
_TERMS = frozenset({"spring", "summer", "fall", "winter"})
_BUNDLES = frozenset({"spring_summer", "fall_winter", "both"})
_PUBLICATION_STATES = frozenset({
    "published_official_url",
    "published_safe_list_fallback",
    "withheld",
    "absent",
})
_SAFE_PUBLICATION_STATES = frozenset({
    "published_official_url",
    "published_safe_list_fallback",
})
_CAPTURE_ITEM_ID_RE = re.compile(r"^accliveitem_[0-9a-f]{32}$")
_PARENT_ROW_ID_RE = re.compile(r"^acadparentrow_[0-9a-f]{32}$")
_BINDING_ID_RE = re.compile(r"^acadauthbind_[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class AcademicParentAuthorityError(RuntimeError):
    """Base exception whose public text never includes database configuration."""


class AcademicParentAuthorityValidationError(AcademicParentAuthorityError, ValueError):
    pass


class AcademicParentAuthorityConflictError(AcademicParentAuthorityError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AcademicParentAuthorityIntegrityError(AcademicParentAuthorityError):
    pass


class AcademicParentAuthorityUnavailableError(AcademicParentAuthorityError):
    pass


class AcademicParentAuthorityAmbiguousCommitError(AcademicParentAuthorityError):
    pass


@dataclass(frozen=True)
class NormalizedAcademicParentAuthority:
    parent_document_id: str
    institution_id: str
    academic_year: int
    title: str
    article_no: str
    attach_no: str
    official_download_url: str
    document_sha256: str
    contains_next_calendar_year_continuation: bool
    document_payload: Mapping[str, object]
    document_fingerprint_sha256: str
    rows: tuple[Mapping[str, object], ...]


@dataclass(frozen=True)
class AcademicParentAuthoritySeedResult:
    status: str
    parent_document_id: str
    academic_year: int
    row_count: int
    document_sha256: str
    document_fingerprint_sha256: str


@dataclass(frozen=True)
class AcademicAuthorityBindingRequest:
    resolution: AcademicParentMatchResult
    matching_policy_version: str
    term_policy_version: str
    parent_document_id: str | None = None


@dataclass(frozen=True)
class NormalizedAcademicAuthorityBinding:
    binding_id: str
    capture_item_id: str
    parent_document_id: str
    parent_row_id: str | None
    resolution_status: str
    academic_year: int | None
    academic_scope_id: str
    primary_term: str | None
    occurrence_term: str | None
    occurrence_season: str | None
    term_memberships: tuple[str, ...]
    subscription_bundle: str | None
    operational_title: str | None
    operational_start: str | None
    operational_end: str | None
    resolution_review_state: str
    auto_activation_eligible: bool
    source_publication_status: str
    representative_url: str | None
    matching_policy_version: str
    term_policy_version: str
    warning_codes: tuple[str, ...]
    evidence: Mapping[str, object]
    binding_fingerprint_sha256: str


@dataclass(frozen=True)
class AcademicAuthorityBindingResult:
    status: str
    binding_id: str
    capture_item_id: str
    parent_document_id: str
    binding_fingerprint_sha256: str


@dataclass(frozen=True)
class PersistedAcademicLiveSourceCaptureItem:
    capture_item_id: str
    capture_row_id: str
    institution_id: str
    board_id: str
    academic_scope_id: str
    pst_sn: str
    source_url: str
    source_ordinal: int
    source_record: Mapping[str, object]
    record_fingerprint: str

    def to_matching_input(self) -> Mapping[str, object]:
        return {
            "captureItemIdentity": self.capture_item_id,
            "institutionId": self.institution_id,
            "boardId": self.board_id,
            "pstSn": self.pst_sn,
            "academicScopeId": self.academic_scope_id,
            "sourceUrl": self.source_url,
            "sourceRecord": _thaw(self.source_record),
        }


class AcademicParentAuthorityStore(Protocol):
    def seed_parent_authority(
        self, parent_schedule: Mapping[str, object],
    ) -> AcademicParentAuthoritySeedResult:
        ...

    def persist_binding(
        self, request: AcademicAuthorityBindingRequest,
    ) -> AcademicAuthorityBindingResult:
        ...

    def read_capture_items(
        self, capture_row_id: str,
    ) -> tuple[PersistedAcademicLiveSourceCaptureItem, ...]:
        ...

    def read_binding(self, binding_id: str) -> NormalizedAcademicAuthorityBinding:
        ...


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_thaw(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_thaw(item) for item in value)
    return value


def _text(value: object, label: str, *, maximum: int = 500) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise AcademicParentAuthorityValidationError(f"invalid {label}")
    return value.strip()


def _optional_text(value: object, label: str, *, maximum: int = 500) -> str | None:
    if value is None:
        return None
    return _text(value, label, maximum=maximum)


def _iso_date(value: object, label: str) -> str | None:
    if value is None:
        return None
    text = _text(value, label, maximum=10)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise AcademicParentAuthorityValidationError(f"invalid {label}") from exc


def _safe_representative_url(
    *,
    state: str,
    url: str | None,
    board_id: str,
    pst_sn: str,
) -> bool:
    if state not in _SAFE_PUBLICATION_STATES:
        return url is None
    if url is None:
        return False
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != "www.kangwon.ac.kr":
        return False
    query = parse_qs(parsed.query, keep_blank_values=True)
    if state == "published_safe_list_fallback":
        return (
            parsed.path == f"/ko/bbs/{board_id}/list.do"
            and parsed.params == ""
            and parsed.fragment == ""
            and not query
        )
    return (
        parsed.path == f"/ko/bbs/{board_id}/detail.do"
        and parsed.params == ""
        and parsed.fragment == ""
        and set(query) == {"pstSn"}
        and query["pstSn"] == [pst_sn]
    )


def academic_authority_binding_id(
    *,
    capture_item_id: str,
    parent_document_id: str,
    matching_policy_version: str,
    term_policy_version: str,
) -> str:
    return f"acadauthbind_{canonical_sha256({
        'captureItemId': capture_item_id,
        'parentDocumentId': parent_document_id,
        'matchingPolicyVersion': matching_policy_version,
        'termPolicyVersion': term_policy_version,
    })[:32]}"


def normalize_academic_parent_authority(
    parent_schedule: Mapping[str, object],
) -> NormalizedAcademicParentAuthority:
    try:
        schedule = load_academic_parent_schedule(parent_schedule)
    except AcademicParentScheduleValidationError as exc:
        raise AcademicParentAuthorityValidationError("invalid parent authority") from exc
    parent = schedule["parentDocument"]
    payload = _thaw(parent)
    return NormalizedAcademicParentAuthority(
        parent_document_id=str(parent["parentDocumentId"]),
        institution_id=str(parent["institutionId"]),
        academic_year=int(parent["academicYear"]),
        title=str(parent["title"]),
        article_no=str(parent["articleNo"]),
        attach_no=str(parent["attachNo"]),
        official_download_url=str(parent["officialDownloadUrl"]),
        document_sha256=str(parent["sha256"]),
        contains_next_calendar_year_continuation=bool(
            parent["containsNextCalendarYearContinuation"]
        ),
        document_payload=payload,
        document_fingerprint_sha256=canonical_sha256(payload),
        rows=tuple(_thaw(row) for row in schedule["rows"]),
    )


def normalize_academic_authority_binding(
    request: AcademicAuthorityBindingRequest,
) -> NormalizedAcademicAuthorityBinding:
    if not isinstance(request, AcademicAuthorityBindingRequest):
        raise AcademicParentAuthorityValidationError("invalid authority binding request")
    resolution = request.resolution
    if not isinstance(resolution, AcademicParentMatchResult):
        raise AcademicParentAuthorityValidationError("invalid authority resolution")
    matching_policy_version = _text(
        request.matching_policy_version, "matching_policy_version", maximum=120,
    )
    term_policy_version = _text(
        request.term_policy_version, "term_policy_version", maximum=120,
    )
    capture_item_id = _text(resolution.capture_item_identity, "capture_item_id")
    if not _CAPTURE_ITEM_ID_RE.fullmatch(capture_item_id):
        raise AcademicParentAuthorityValidationError("invalid capture_item_id")
    requested_parent_document_id = _optional_text(
        request.parent_document_id, "parent_document_id",
    )
    resolution_parent_document_id = _optional_text(
        resolution.parent_document_id, "resolution parent_document_id",
    )
    if (
        requested_parent_document_id is not None
        and resolution_parent_document_id is not None
        and requested_parent_document_id != resolution_parent_document_id
    ):
        raise AcademicParentAuthorityValidationError("parent document identity mismatch")
    parent_document_id = _text(
        requested_parent_document_id or resolution_parent_document_id,
        "parent_document_id",
    )
    parent_row_id = _optional_text(resolution.parent_row_id, "parent_row_id")
    if parent_row_id is not None and not _PARENT_ROW_ID_RE.fullmatch(parent_row_id):
        raise AcademicParentAuthorityValidationError("invalid parent_row_id")
    if resolution.status not in _BINDING_STATUSES:
        raise AcademicParentAuthorityValidationError("invalid resolution_status")
    if resolution.academic_scope_id not in set(_SCOPES.values()):
        raise AcademicParentAuthorityValidationError("invalid academic_scope_id")
    if resolution.review_state not in {"auto_confirmed", "requires_review"}:
        raise AcademicParentAuthorityValidationError("invalid resolution_review_state")
    if resolution.publication_state not in _PUBLICATION_STATES:
        raise AcademicParentAuthorityValidationError("invalid source_publication_status")
    if not isinstance(resolution.auto_activation_eligible, bool):
        raise AcademicParentAuthorityValidationError("invalid auto_activation_eligible")

    evidence = _thaw(resolution.evidence)
    if not isinstance(evidence, Mapping):
        raise AcademicParentAuthorityValidationError("invalid evidence")
    capture_evidence = evidence.get("captureItem")
    parent_evidence = evidence.get("parentDocument")
    row_evidence = evidence.get("parentRow")
    term_evidence = evidence.get("termBundle")
    if not isinstance(capture_evidence, Mapping):
        raise AcademicParentAuthorityValidationError("incomplete capture evidence")
    if capture_evidence.get("captureItemIdentity") != capture_item_id:
        raise AcademicParentAuthorityValidationError("capture identity evidence mismatch")
    board_id = capture_evidence.get("boardId")
    pst_sn = capture_evidence.get("pstSn")
    if (
        not isinstance(board_id, str)
        or resolution.academic_scope_id != _SCOPES.get(board_id)
        or not isinstance(pst_sn, str)
        or not pst_sn.isdigit()
    ):
        raise AcademicParentAuthorityValidationError("capture scope evidence mismatch")
    academic_year = resolution.academic_year
    if parent_row_id is None:
        if academic_year is not None or parent_evidence is not None or row_evidence is not None:
            raise AcademicParentAuthorityValidationError("rowless binding has parent membership")
    else:
        if not isinstance(parent_evidence, Mapping) or not isinstance(row_evidence, Mapping):
            raise AcademicParentAuthorityValidationError("incomplete parent authority evidence")
        if parent_evidence.get("parentDocumentId") != parent_document_id:
            raise AcademicParentAuthorityValidationError("parent document evidence mismatch")
        if (
            isinstance(academic_year, bool)
            or not isinstance(academic_year, int)
            or academic_year != parent_evidence.get("academicYear")
        ):
            raise AcademicParentAuthorityValidationError("academic year is not parent membership")
        if row_evidence.get("parentRowId") != parent_row_id:
            raise AcademicParentAuthorityValidationError("parent row evidence mismatch")

    primary_term = _optional_text(resolution.primary_term, "primary_term", maximum=20)
    subscription_bundle = _optional_text(
        resolution.subscription_bundle, "subscription_bundle", maximum=30,
    )
    memberships: tuple[str, ...] = ()
    if isinstance(term_evidence, Mapping):
        raw_memberships = term_evidence.get("termMemberships")
        if isinstance(raw_memberships, list) and all(
            isinstance(value, str) for value in raw_memberships
        ):
            memberships = tuple(raw_memberships)
    if primary_term is None and subscription_bundle is None and not memberships:
        pass
    elif (
        primary_term not in _TERMS
        or subscription_bundle not in _BUNDLES
        or not memberships
        or len(set(memberships)) != len(memberships)
        or not set(memberships) <= _TERMS
        or primary_term not in memberships
    ):
        raise AcademicParentAuthorityValidationError("incomplete term and bundle evidence")

    operational_title = _optional_text(
        resolution.operational_title, "operational_title", maximum=500,
    )
    operational_start = _iso_date(resolution.operational_start, "operational_start")
    operational_end = _iso_date(resolution.operational_end, "operational_end")
    if (
        operational_start is not None
        and operational_end is not None
        and operational_end < operational_start
    ):
        raise AcademicParentAuthorityValidationError("invalid operational schedule")
    warnings = resolution.warnings
    if (
        not isinstance(warnings, tuple)
        or any(not isinstance(value, str) or not value for value in warnings)
        or len(set(warnings)) != len(warnings)
    ):
        raise AcademicParentAuthorityValidationError("invalid warning_codes")
    representative_url = _optional_text(
        resolution.representative_url, "representative_url", maximum=2000,
    )
    if not _safe_representative_url(
        state=resolution.publication_state,
        url=representative_url,
        board_id=board_id,
        pst_sn=pst_sn,
    ):
        raise AcademicParentAuthorityValidationError("unsafe representative_url")

    approved = resolution.status in _APPROVED_STATUSES
    if resolution.auto_activation_eligible and not (
        approved
        and resolution.review_state == "auto_confirmed"
        and resolution.publication_state in _SAFE_PUBLICATION_STATES
    ):
        raise AcademicParentAuthorityValidationError("invalid approval cross-field state")
    if not resolution.auto_activation_eligible and resolution.review_state != "requires_review":
        raise AcademicParentAuthorityValidationError("nonpublishable binding must be review-only")

    natural_identity = {
        "captureItemId": capture_item_id,
        "parentDocumentId": parent_document_id,
        "matchingPolicyVersion": matching_policy_version,
        "termPolicyVersion": term_policy_version,
    }
    binding_id = academic_authority_binding_id(
        capture_item_id=capture_item_id,
        parent_document_id=parent_document_id,
        matching_policy_version=matching_policy_version,
        term_policy_version=term_policy_version,
    )
    payload: dict[str, object] = {
        "bindingId": binding_id,
        **natural_identity,
        "parentRowId": parent_row_id,
        "resolutionStatus": resolution.status,
        "academicYear": academic_year,
        "academicScopeId": resolution.academic_scope_id,
        "primaryTerm": primary_term,
        "occurrenceTerm": None,
        "occurrenceSeason": None,
        "termMemberships": list(memberships),
        "subscriptionBundle": subscription_bundle,
        "operationalTitle": operational_title,
        "operationalStart": operational_start,
        "operationalEnd": operational_end,
        "resolutionReviewState": resolution.review_state,
        "autoActivationEligible": resolution.auto_activation_eligible,
        "sourcePublicationStatus": resolution.publication_state,
        "representativeUrl": representative_url,
        "warningCodes": list(warnings),
        "evidence": evidence,
    }
    fingerprint = canonical_sha256(payload)
    return NormalizedAcademicAuthorityBinding(
        binding_id=binding_id,
        capture_item_id=capture_item_id,
        parent_document_id=parent_document_id,
        parent_row_id=parent_row_id,
        resolution_status=resolution.status,
        academic_year=academic_year,
        academic_scope_id=resolution.academic_scope_id,
        primary_term=primary_term,
        occurrence_term=None,
        occurrence_season=None,
        term_memberships=memberships,
        subscription_bundle=subscription_bundle,
        operational_title=operational_title,
        operational_start=operational_start,
        operational_end=operational_end,
        resolution_review_state=resolution.review_state,
        auto_activation_eligible=resolution.auto_activation_eligible,
        source_publication_status=resolution.publication_state,
        representative_url=representative_url,
        matching_policy_version=matching_policy_version,
        term_policy_version=term_policy_version,
        warning_codes=warnings,
        evidence=evidence,
        binding_fingerprint_sha256=fingerprint,
    )


def academic_authority_binding_fingerprint(
    binding: NormalizedAcademicAuthorityBinding,
) -> str:
    """Recompute the immutable payload digest from a normalized binding row."""
    if not isinstance(binding, NormalizedAcademicAuthorityBinding):
        raise AcademicParentAuthorityValidationError("invalid normalized authority binding")
    return canonical_sha256({
        "bindingId": binding.binding_id,
        "captureItemId": binding.capture_item_id,
        "parentDocumentId": binding.parent_document_id,
        "matchingPolicyVersion": binding.matching_policy_version,
        "termPolicyVersion": binding.term_policy_version,
        "parentRowId": binding.parent_row_id,
        "resolutionStatus": binding.resolution_status,
        "academicYear": binding.academic_year,
        "academicScopeId": binding.academic_scope_id,
        "primaryTerm": binding.primary_term,
        "occurrenceTerm": binding.occurrence_term,
        "occurrenceSeason": binding.occurrence_season,
        "termMemberships": list(binding.term_memberships),
        "subscriptionBundle": binding.subscription_bundle,
        "operationalTitle": binding.operational_title,
        "operationalStart": binding.operational_start,
        "operationalEnd": binding.operational_end,
        "resolutionReviewState": binding.resolution_review_state,
        "autoActivationEligible": binding.auto_activation_eligible,
        "sourcePublicationStatus": binding.source_publication_status,
        "representativeUrl": binding.representative_url,
        "warningCodes": list(binding.warning_codes),
        "evidence": _thaw(binding.evidence),
    })


def validate_academic_authority_binding_capture_item(
    binding: NormalizedAcademicAuthorityBinding,
    capture_item: PersistedAcademicLiveSourceCaptureItem,
) -> None:
    """Prove that a binding projection came from its immutable capture item."""
    if (
        not isinstance(binding, NormalizedAcademicAuthorityBinding)
        or not isinstance(capture_item, PersistedAcademicLiveSourceCaptureItem)
    ):
        raise AcademicParentAuthorityValidationError("invalid capture binding evidence")
    evidence = binding.evidence.get("captureItem")
    if not isinstance(evidence, Mapping):
        raise AcademicParentAuthorityValidationError("missing capture evidence")
    if (
        binding.capture_item_id != capture_item.capture_item_id
        or evidence.get("captureItemIdentity") != capture_item.capture_item_id
        or evidence.get("institutionId") != capture_item.institution_id
        or evidence.get("boardId") != capture_item.board_id
        or evidence.get("pstSn") != capture_item.pst_sn
        or evidence.get("academicScopeId") != capture_item.academic_scope_id
        or evidence.get("sourceUrl") != capture_item.source_url
        or binding.academic_scope_id != capture_item.academic_scope_id
    ):
        raise AcademicParentAuthorityValidationError("capture identity or scope mismatch")
    record = capture_item.source_record
    pst_sn = record.get("pstSn")
    if pst_sn is not None and str(pst_sn) != capture_item.pst_sn:
        raise AcademicParentAuthorityValidationError("capture record pstSn mismatch")
    title = record.get("ttl")
    expected_title = title.strip() if isinstance(title, str) and title.strip() else None

    def source_date(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            return None

    if (
        binding.operational_title != expected_title
        or binding.operational_start != source_date(record.get("etc1Cn"))
        or binding.operational_end != source_date(record.get("etc3Cn"))
    ):
        raise AcademicParentAuthorityValidationError("operational schedule diverges from capture")
    source_url = capture_item.source_url
    parsed = urlparse(source_url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    if (
        parsed.scheme == "https"
        and parsed.netloc == "www.kangwon.ac.kr"
        and parsed.path == f"/ko/bbs/{capture_item.board_id}/detail.do"
        and parsed.params == ""
        and parsed.fragment == ""
        and set(query) == {"pstSn"}
        and query["pstSn"] == [capture_item.pst_sn]
    ):
        expected_publication = "published_official_url"
        expected_representative = source_url
    elif (
        parsed.scheme == "https"
        and parsed.netloc == "www.kangwon.ac.kr"
        and parsed.path == f"/ko/bbs/{capture_item.board_id}/list.do"
        and parsed.params == ""
        and parsed.fragment == ""
        and not query
    ):
        expected_publication = "published_safe_list_fallback"
        expected_representative = source_url
    else:
        expected_publication = "withheld"
        expected_representative = None
    if (
        binding.source_publication_status != expected_publication
        or binding.representative_url != expected_representative
    ):
        raise AcademicParentAuthorityValidationError("publication diverges from capture URL")


__all__ = [
    "AcademicAuthorityBindingRequest",
    "AcademicAuthorityBindingResult",
    "AcademicParentAuthorityAmbiguousCommitError",
    "AcademicParentAuthorityConflictError",
    "AcademicParentAuthorityError",
    "AcademicParentAuthorityIntegrityError",
    "AcademicParentAuthoritySeedResult",
    "AcademicParentAuthorityStore",
    "AcademicParentAuthorityUnavailableError",
    "AcademicParentAuthorityValidationError",
    "NormalizedAcademicAuthorityBinding",
    "NormalizedAcademicParentAuthority",
    "PersistedAcademicLiveSourceCaptureItem",
    "academic_authority_binding_id",
    "academic_authority_binding_fingerprint",
    "normalize_academic_authority_binding",
    "normalize_academic_parent_authority",
    "validate_academic_authority_binding_capture_item",
]
