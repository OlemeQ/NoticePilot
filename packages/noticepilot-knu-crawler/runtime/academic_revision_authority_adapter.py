"""Adapt active CalendarEvent revision authority into academic eligibility input."""
from __future__ import annotations

import re
from typing import Mapping, Sequence

from runtime.academic_feed_eligibility import (
    ACADEMIC_DECISION_SCHEMA_VERSION,
    AcademicEligibilityValidationError,
    evaluate_academic_feed_eligibility,
    validate_academic_feed_eligibility_decision,
)

ACADEMIC_AUTHORITY_SCHEMA_VERSION = "noticepilot.academicCalendarRevisionAuthority.v0.1"
_AUTHORITY_KEYS = frozenset({
    "schemaVersion", "calendarEventId", "calendarEventRevisionId", "reconciliationDomain",
    "academicCalendarScopeId", "reviewState", "hasValidNormalizedDate",
    "hasAuthoritativeOperationalDate", "representativeSourceLinkId",
    "representativeSourcePublicationStatus",
})
_EVENT_ID = re.compile(r"^evt_[0-9a-f]{32}$")
_REVISION_ID = re.compile(r"^evrev_[0-9a-f]{32}$")
_SOURCE_LINK_ID = re.compile(r"^evsrc_[0-9a-f]{32}$")
_SCOPES = frozenset({"chuncheon_samcheok", "gangneung_wonju"})
_REVIEW_STATES = frozenset({"auto_confirmed", "requires_review", "unknown"})
_PUBLICATION_STATUSES = frozenset({
    "published_official_url", "published_safe_list_fallback", "withheld", "absent",
})


class AcademicAuthorityValidationError(ValueError):
    """Raised for malformed companion authority records."""


def _require_id(value: object, pattern: re.Pattern[str], field: str) -> None:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise AcademicAuthorityValidationError(f"{field} has invalid opaque ID form")


def validate_academic_calendar_revision_authority(authority: Mapping[str, object]) -> None:
    if not isinstance(authority, Mapping):
        raise AcademicAuthorityValidationError("academic authority must be an object")
    if set(authority) != _AUTHORITY_KEYS:
        raise AcademicAuthorityValidationError("academic authority keys are not strict")
    if authority["schemaVersion"] != ACADEMIC_AUTHORITY_SCHEMA_VERSION:
        raise AcademicAuthorityValidationError("unsupported academic authority schemaVersion")
    _require_id(authority["calendarEventId"], _EVENT_ID, "calendarEventId")
    _require_id(authority["calendarEventRevisionId"], _REVISION_ID, "calendarEventRevisionId")
    if authority["reconciliationDomain"] != "official_academic_calendar":
        raise AcademicAuthorityValidationError("unsupported reconciliationDomain")
    if authority["academicCalendarScopeId"] not in _SCOPES:
        raise AcademicAuthorityValidationError("unsupported academicCalendarScopeId")
    if authority["reviewState"] not in _REVIEW_STATES:
        raise AcademicAuthorityValidationError("unsupported reviewState")
    if type(authority["hasValidNormalizedDate"]) is not bool:
        raise AcademicAuthorityValidationError("hasValidNormalizedDate must be boolean")
    if type(authority["hasAuthoritativeOperationalDate"]) is not bool:
        raise AcademicAuthorityValidationError("hasAuthoritativeOperationalDate must be boolean")
    publication_status = authority["representativeSourcePublicationStatus"]
    if publication_status not in _PUBLICATION_STATUSES:
        raise AcademicAuthorityValidationError("unsupported representativeSourcePublicationStatus")
    source_link_id = authority["representativeSourceLinkId"]
    if publication_status == "absent":
        if source_link_id is not None:
            raise AcademicAuthorityValidationError("absent representative source requires null link ID")
    elif not isinstance(source_link_id, str) or not _SOURCE_LINK_ID.fullmatch(source_link_id):
        raise AcademicAuthorityValidationError(
            "published or withheld representative source requires a valid source-link ID"
        )


def _fail_closed() -> dict[str, object]:
    decision: dict[str, object] = {
        "schemaVersion": ACADEMIC_DECISION_SCHEMA_VERSION,
        "eligible": False,
        "reason": "review_state_unknown",
    }
    validate_academic_feed_eligibility_decision(decision)
    return decision


def evaluate_academic_calendar_event_eligibility(
    *,
    calendar_event: Mapping[str, object],
    revisions: Sequence[Mapping[str, object]],
    authority_records: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    """Fail closed unless the event's active revision has one valid companion."""
    try:
        event_id = calendar_event.get("calendarEventId")
        active_revision_id = calendar_event.get("activeRevisionId")
        _require_id(event_id, _EVENT_ID, "calendarEventId")
        _require_id(active_revision_id, _REVISION_ID, "activeRevisionId")

        active_revisions = [
            revision for revision in revisions
            if isinstance(revision, Mapping) and revision.get("revisionId") == active_revision_id
        ]
        if len(active_revisions) != 1:
            return _fail_closed()
        revision = active_revisions[0]
        if revision.get("calendarEventId") != event_id:
            return _fail_closed()

        companions = [
            record for record in authority_records
            if isinstance(record, Mapping) and record.get("calendarEventRevisionId") == active_revision_id
        ]
        if len(companions) != 1:
            return _fail_closed()
        authority = companions[0]
        validate_academic_calendar_revision_authority(authority)
        if authority["calendarEventId"] != event_id:
            return _fail_closed()
        if authority["calendarEventRevisionId"] != active_revision_id:
            return _fail_closed()
        if authority["reconciliationDomain"] != "official_academic_calendar":
            return _fail_closed()

        input_view: dict[str, object] = {
            "schemaVersion": "noticepilot.academicFeedEligibilityInputView.v0.1",
            "calendarEventId": event_id,
            "activeRevisionId": active_revision_id,
            "authorityRevisionId": authority["calendarEventRevisionId"],
            "activeRevisionReviewState": authority["reviewState"],
            "hasValidNormalizedDate": authority["hasValidNormalizedDate"],
            "hasAuthoritativeOperationalDate": authority["hasAuthoritativeOperationalDate"],
            "representativeSourcePublicationStatus": authority["representativeSourcePublicationStatus"],
            "academicCalendarScopeId": authority["academicCalendarScopeId"],
        }
        decision = evaluate_academic_feed_eligibility(input_view)
        validate_academic_feed_eligibility_decision(decision)
        return decision
    except (AcademicAuthorityValidationError, AcademicEligibilityValidationError, AttributeError, TypeError):
        return _fail_closed()


__all__ = [
    "ACADEMIC_AUTHORITY_SCHEMA_VERSION", "AcademicAuthorityValidationError",
    "evaluate_academic_calendar_event_eligibility", "validate_academic_calendar_revision_authority",
]
