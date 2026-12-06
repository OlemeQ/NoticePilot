"""Strict contracts for QRS event identity, source links, and receipts."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Mapping, Protocol

from noticepilot_postgres_persistence import canonical_sha256


APPROVED_PARENT_DOCUMENT_SHA256 = (
    "fda08ec20952def1617595f83aefa5c75cf34877a118939a4daf99d89625953e"
)
_BINDING_ID = re.compile(r"^acadauthbind_[0-9a-f]{32}$")
_EVENT_ID = re.compile(r"^evt_[0-9a-f]{32}$")
_REVISION_ID = re.compile(r"^evrev_[0-9a-f]{32}$")
_SOURCE_LINK_ID = re.compile(r"^evsrc_[0-9a-f]{32}$")


class AcademicAuthorityActivationError(RuntimeError):
    """Base exception with redacted public messages."""


class AcademicAuthorityActivationValidationError(
    AcademicAuthorityActivationError, ValueError
):
    pass


class AcademicAuthorityActivationConflictError(AcademicAuthorityActivationError):
    pass


class AcademicAuthorityActivationIntegrityError(AcademicAuthorityActivationError):
    pass


class AcademicAuthorityActivationUnavailableError(AcademicAuthorityActivationError):
    pass


@dataclass(frozen=True)
class AcademicAuthorityActivationCandidate:
    binding_id: str
    binding_fingerprint_sha256: str
    capture_item_id: str
    parent_document_id: str
    parent_row_id: str
    institution_id: str
    academic_year: int
    academic_scope_id: str
    primary_term: str
    subscription_bundle: str
    operational_title: str
    operational_start: str
    operational_end: str
    resolution_status: str
    resolution_review_state: str
    auto_activation_eligible: bool
    source_publication_status: str
    representative_url: str
    board_id: str
    pst_sn: str
    observed_source_url: str
    document_sha256: str
    evidence: Mapping[str, object]


@dataclass(frozen=True)
class AcademicAuthorityEventIdentity:
    event_identity_key: str
    calendar_event_id: str


@dataclass(frozen=True)
class AcademicAuthoritySourceLink:
    source_link_id: str
    source_identity_key: str


@dataclass(frozen=True)
class AcademicAuthorityHistoricalActivation:
    active_revision_id: str
    head_generation: int
    activation_status: str


@dataclass(frozen=True)
class AcademicAuthorityPreparedActivation:
    candidate: AcademicAuthorityActivationCandidate
    identity: AcademicAuthorityEventIdentity
    source_link: AcademicAuthoritySourceLink


@dataclass(frozen=True)
class AcademicAuthorityReceiptRequest:
    binding_id: str
    event_identity_key: str
    calendar_event_id: str
    source_link_id: str
    active_revision_id: str
    head_generation: int
    activation_status: str
    projection: Mapping[str, object]


@dataclass(frozen=True)
class AcademicAuthorityActivationReceipt:
    receipt_id: str
    binding_id: str
    event_identity_key: str
    calendar_event_id: str
    source_link_id: str
    active_revision_id: str
    head_generation: int
    activation_status: str
    projection_fingerprint_sha256: str


@dataclass(frozen=True)
class AcademicAuthorityActivationResult:
    status: str
    binding_id: str
    calendar_event_id: str
    active_revision_id: str
    head_generation: int


class AcademicAuthorityActivationStore(Protocol):
    def load_candidate(self, binding_id: str) -> AcademicAuthorityActivationCandidate:
        ...

    def prepare_activation(
        self, candidate: AcademicAuthorityActivationCandidate,
    ) -> tuple[AcademicAuthorityEventIdentity, AcademicAuthoritySourceLink]:
        ...

    def read_receipt(
        self, binding_id: str,
    ) -> AcademicAuthorityActivationReceipt | None:
        ...

    def find_binding_activation(
        self,
        candidate: AcademicAuthorityActivationCandidate,
        identity: AcademicAuthorityEventIdentity,
        source_link: AcademicAuthoritySourceLink,
        projection: Mapping[str, object],
    ) -> AcademicAuthorityHistoricalActivation | None:
        ...

    def persist_receipt(
        self, request: AcademicAuthorityReceiptRequest,
    ) -> AcademicAuthorityActivationReceipt:
        ...


def validate_binding_id(value: object) -> str:
    if not isinstance(value, str) or not _BINDING_ID.fullmatch(value):
        raise AcademicAuthorityActivationValidationError("invalid binding ID")
    return value


def event_identity_key(candidate: AcademicAuthorityActivationCandidate) -> str:
    return canonical_sha256({
        "institutionId": candidate.institution_id,
        "academicYear": candidate.academic_year,
        "parentRowId": candidate.parent_row_id,
        "academicScopeId": candidate.academic_scope_id,
    })


def projection_for(candidate: AcademicAuthorityActivationCandidate) -> dict[str, object]:
    return {
        "title": candidate.operational_title,
        "startDate": candidate.operational_start,
        "endDate": candidate.operational_end,
        "academicYear": candidate.academic_year,
        "academicScopeId": candidate.academic_scope_id,
        "primaryTerm": candidate.primary_term,
        "subscriptionBundle": candidate.subscription_bundle,
    }


def validate_approved_candidate(candidate: AcademicAuthorityActivationCandidate) -> None:
    try:
        start = date.fromisoformat(candidate.operational_start)
        end = date.fromisoformat(candidate.operational_end)
    except (TypeError, ValueError) as exc:
        raise AcademicAuthorityActivationValidationError(
            "binding is not approved for activation"
        ) from exc
    if (
        not _BINDING_ID.fullmatch(candidate.binding_id)
        or candidate.resolution_status not in {"exact_match", "strict_extension_match"}
        or candidate.resolution_review_state != "auto_confirmed"
        or candidate.auto_activation_eligible is not True
        or candidate.institution_id != "kangwon.ac.kr"
        or candidate.academic_year != 2026
        or not candidate.parent_row_id
        or candidate.academic_scope_id
        not in {"chuncheon_samcheok", "gangneung_wonju"}
        or candidate.primary_term not in {"spring", "summer", "fall", "winter"}
        or candidate.subscription_bundle
        not in {"spring_summer", "fall_winter", "both"}
        or not candidate.operational_title.strip()
        or end < start
        or candidate.source_publication_status
        not in {"published_official_url", "published_safe_list_fallback"}
        or not candidate.representative_url
        or candidate.document_sha256 != APPROVED_PARENT_DOCUMENT_SHA256
        or candidate.board_id not in {"714", "873"}
        or not candidate.pst_sn.isdigit()
    ):
        raise AcademicAuthorityActivationValidationError(
            "binding is not approved for activation"
        )


def validate_receipt_request(request: AcademicAuthorityReceiptRequest) -> None:
    validate_binding_id(request.binding_id)
    if (
        not re.fullmatch(r"^[0-9a-f]{64}$", request.event_identity_key)
        or not _EVENT_ID.fullmatch(request.calendar_event_id)
        or not _SOURCE_LINK_ID.fullmatch(request.source_link_id)
        or not _REVISION_ID.fullmatch(request.active_revision_id)
        or isinstance(request.head_generation, bool)
        or request.head_generation < 1
        or request.activation_status not in {"created", "activated", "reused"}
        or not isinstance(request.projection, Mapping)
    ):
        raise AcademicAuthorityActivationValidationError("invalid activation receipt")


__all__ = [
    "APPROVED_PARENT_DOCUMENT_SHA256",
    "AcademicAuthorityActivationCandidate",
    "AcademicAuthorityActivationConflictError",
    "AcademicAuthorityActivationError",
    "AcademicAuthorityActivationIntegrityError",
    "AcademicAuthorityActivationReceipt",
    "AcademicAuthorityActivationResult",
    "AcademicAuthorityActivationStore",
    "AcademicAuthorityActivationUnavailableError",
    "AcademicAuthorityActivationValidationError",
    "AcademicAuthorityEventIdentity",
    "AcademicAuthorityHistoricalActivation",
    "AcademicAuthorityPreparedActivation",
    "AcademicAuthorityReceiptRequest",
    "AcademicAuthoritySourceLink",
    "event_identity_key",
    "projection_for",
    "validate_approved_candidate",
    "validate_binding_id",
    "validate_receipt_request",
]
