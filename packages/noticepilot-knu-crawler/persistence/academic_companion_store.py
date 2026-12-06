"""Strict contracts shared by the internal academic PostgreSQL store."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Protocol

from runtime.academic_revision_authority_adapter import (
    AcademicAuthorityValidationError,
    validate_academic_calendar_revision_authority,
)


_EVENT_ID = re.compile(r"^evt_[0-9a-f]{32}$")
_REVISION_ID = re.compile(r"^evrev_[0-9a-f]{32}$")
_EVENT_SCHEMA_VERSION = "noticepilot.calendarEventRegistryEvent.v0.1"
_REVISION_SCHEMA_VERSION = "noticepilot.calendarEventRevision.v0.1"
_AUTHORITY_DOMAIN = "official_academic_calendar"

_EVENT_KEYS = {
    "schemaVersion",
    "calendarEventId",
    "idStrategy",
    "registryId",
    "canonicalCandidateId",
    "canonicalSourceNoticeId",
    "sourceCandidateIds",
    "sourceNoticeIds",
    "relationBasis",
    "projection",
    "status",
    "revisionNumber",
    "sequence",
    "activeRevisionId",
    "version",
    "createdAt",
    "updatedAt",
    "icsUidMigrationPerformed",
}

_REVISION_KEYS = {
    "schemaVersion",
    "revisionId",
    "calendarEventId",
    "revisionNumber",
    "sequence",
    "kind",
    "sourceCandidateId",
    "previousRevisionId",
    "projection",
    "active",
    "recordedAt",
    "evidencePairIds",
}


class AcademicStoreError(RuntimeError):
    """Base class for redacted internal-store failures."""


class AcademicStoreValidationError(AcademicStoreError, ValueError):
    pass


class AcademicConflictError(AcademicStoreError):
    pass


class AcademicIntegrityError(AcademicStoreError):
    pass


class AcademicNotFoundError(AcademicStoreError):
    pass


class AcademicStoreUnavailableError(AcademicStoreError):
    pass


class AcademicAmbiguousCommitError(AcademicStoreError):
    """The transaction committed but the caller could not observe success."""


@dataclass(frozen=True)
class AcademicActivationRequest:
    calendar_event: Mapping[str, object]
    revision: Mapping[str, object]
    authority: Mapping[str, object]
    expected_active_revision_id: str | None
    expected_head_generation: int | None


@dataclass(frozen=True)
class AcademicActivationResult:
    status: str
    calendar_event_id: str
    active_revision_id: str
    head_generation: int
    eligibility_decision: Mapping[str, object]


class AcademicCompanionStore(Protocol):
    def activate(self, request: AcademicActivationRequest) -> AcademicActivationResult:
        ...

    def load_active_context(self, calendar_event_id: str) -> Mapping[str, object]:
        ...

    def list_revision_history(self, calendar_event_id: str) -> list[Mapping[str, object]]:
        ...

    def verify_integrity(self) -> None:
        ...


def _require_exact_mapping(value: Mapping[str, object], keys: set[str], label: str) -> None:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise AcademicStoreValidationError(f"invalid {label}")


def _require_event_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _EVENT_ID.fullmatch(value):
        raise AcademicStoreValidationError(f"invalid {label}")
    return value


def _require_revision_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _REVISION_ID.fullmatch(value):
        raise AcademicStoreValidationError(f"invalid {label}")
    return value


def _require_nonnegative_int(value: object, label: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise AcademicStoreValidationError(f"invalid {label}")
    return value


def validate_calendar_event_payload(value: Mapping[str, object]) -> None:
    _require_exact_mapping(value, _EVENT_KEYS, "calendar event")
    if value.get("schemaVersion") != _EVENT_SCHEMA_VERSION:
        raise AcademicStoreValidationError("invalid calendar event schemaVersion")
    _require_event_id(value.get("calendarEventId"), "calendar event ID")
    _require_revision_id(value.get("activeRevisionId"), "calendar event active revision ID")
    if value.get("idStrategy") != "registry_assigned_opaque_v0":
        raise AcademicStoreValidationError("invalid calendar event idStrategy")
    if value.get("relationBasis") not in {"singleton", "duplicate", "extension"}:
        raise AcademicStoreValidationError("invalid calendar event relationBasis")
    if value.get("status") not in {"published", "updated", "cancelled", "suppressed"}:
        raise AcademicStoreValidationError("invalid calendar event status")
    if value.get("icsUidMigrationPerformed") is not False:
        raise AcademicStoreValidationError("invalid calendar event ICS migration state")
    _require_nonnegative_int(value.get("revisionNumber"), "calendar event revision number", minimum=1)
    _require_nonnegative_int(value.get("sequence"), "calendar event sequence")
    _require_nonnegative_int(value.get("version"), "calendar event version")
    for field in ("registryId", "canonicalCandidateId", "canonicalSourceNoticeId", "createdAt", "updatedAt"):
        if not isinstance(value.get(field), str) or not value[field]:
            raise AcademicStoreValidationError(f"invalid calendar event {field}")
    for field in ("sourceCandidateIds", "sourceNoticeIds"):
        values = value.get(field)
        if not isinstance(values, list) or not values or any(not isinstance(item, str) for item in values):
            raise AcademicStoreValidationError(f"invalid calendar event {field}")
        if len(set(values)) != len(values):
            raise AcademicStoreValidationError(f"duplicate calendar event {field}")
    if not isinstance(value.get("projection"), Mapping):
        raise AcademicStoreValidationError("invalid calendar event projection")


def validate_calendar_event_revision_payload(value: Mapping[str, object]) -> None:
    _require_exact_mapping(value, _REVISION_KEYS, "calendar event revision")
    if value.get("schemaVersion") != _REVISION_SCHEMA_VERSION:
        raise AcademicStoreValidationError("invalid calendar event revision schemaVersion")
    _require_revision_id(value.get("revisionId"), "revision ID")
    _require_event_id(value.get("calendarEventId"), "revision calendar event ID")
    _require_nonnegative_int(value.get("revisionNumber"), "revision number", minimum=1)
    _require_nonnegative_int(value.get("sequence"), "revision sequence")
    if value.get("kind") not in {"created", "created_from_duplicate_sources", "extension"}:
        raise AcademicStoreValidationError("invalid revision kind")
    if not isinstance(value.get("sourceCandidateId"), str) or not value["sourceCandidateId"]:
        raise AcademicStoreValidationError("invalid revision source candidate")
    previous = value.get("previousRevisionId")
    if previous is not None:
        _require_revision_id(previous, "previous revision ID")
    if value.get("active") is not True:
        raise AcademicStoreValidationError("academic revision must be active")
    if not isinstance(value.get("recordedAt"), str) or not value["recordedAt"]:
        raise AcademicStoreValidationError("invalid revision recordedAt")
    evidence = value.get("evidencePairIds")
    if not isinstance(evidence, list) or any(not isinstance(item, str) for item in evidence):
        raise AcademicStoreValidationError("invalid revision evidence pairs")
    if len(set(evidence)) != len(evidence):
        raise AcademicStoreValidationError("duplicate revision evidence pairs")
    if not isinstance(value.get("projection"), Mapping):
        raise AcademicStoreValidationError("invalid revision projection")


def validate_academic_activation_request(request: AcademicActivationRequest) -> None:
    if not isinstance(request, AcademicActivationRequest):
        raise AcademicStoreValidationError("invalid activation request")
    event = request.calendar_event
    revision = request.revision
    authority = request.authority
    validate_calendar_event_payload(event)
    validate_calendar_event_revision_payload(revision)
    try:
        validate_academic_calendar_revision_authority(authority)
    except AcademicAuthorityValidationError as exc:
        raise AcademicStoreValidationError("invalid academic authority") from exc

    event_id = _require_event_id(event.get("calendarEventId"), "calendar event ID")
    revision_id = _require_revision_id(revision.get("revisionId"), "revision ID")
    if event.get("activeRevisionId") != revision_id:
        raise AcademicStoreValidationError("active revision relationship is invalid")
    if revision.get("calendarEventId") != event_id:
        raise AcademicStoreValidationError("revision event relationship is invalid")
    if authority.get("calendarEventId") != event_id:
        raise AcademicStoreValidationError("authority event relationship is invalid")
    if authority.get("calendarEventRevisionId") != revision_id:
        raise AcademicStoreValidationError("authority revision relationship is invalid")
    if authority.get("reconciliationDomain") != _AUTHORITY_DOMAIN:
        raise AcademicStoreValidationError("authority reconciliation domain is invalid")

    expected_revision = request.expected_active_revision_id
    expected_generation = request.expected_head_generation
    if expected_revision is None and expected_generation is None:
        if revision.get("previousRevisionId") is not None:
            raise AcademicStoreValidationError("first revision must not reference a previous revision")
        return
    if expected_revision is None or expected_generation is None:
        raise AcademicStoreValidationError("expected head values must be supplied together")
    _require_revision_id(expected_revision, "expected active revision ID")
    _require_nonnegative_int(expected_generation, "expected head generation", minimum=1)
    if revision.get("previousRevisionId") != expected_revision:
        raise AcademicStoreValidationError("previous revision does not match expected head")
