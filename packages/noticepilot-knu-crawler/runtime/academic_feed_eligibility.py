"""Strict, pure eligibility evaluation for official academic calendars.

This module is internal-only.  It neither persists authority records nor
activates feed, snapshot, or ICS publication.
"""
from __future__ import annotations

import re
from typing import Mapping

ACADEMIC_INPUT_SCHEMA_VERSION = "noticepilot.academicFeedEligibilityInputView.v0.1"
ACADEMIC_DECISION_SCHEMA_VERSION = "noticepilot.academicFeedEligibilityDecision.v0.1"

_EVENT_ID = re.compile(r"^evt_[0-9a-f]{32}$")
_REVISION_ID = re.compile(r"^evrev_[0-9a-f]{32}$")
_SCOPES = frozenset({"chuncheon_samcheok", "gangneung_wonju"})
_REVIEW_STATES = frozenset({"auto_confirmed", "requires_review", "unknown"})
_PUBLICATION_STATUSES = frozenset({
    "published_official_url", "published_safe_list_fallback", "withheld", "absent",
})
_REASONS = frozenset({
    "review_state_requires_review", "review_state_unknown", "invalid_normalized_date",
    "missing_authoritative_operational_date", "representative_source_withheld",
    "eligible_active_revision_confirmed",
})
_INPUT_KEYS = frozenset({
    "schemaVersion", "calendarEventId", "activeRevisionId", "authorityRevisionId",
    "activeRevisionReviewState", "hasValidNormalizedDate", "hasAuthoritativeOperationalDate",
    "representativeSourcePublicationStatus", "academicCalendarScopeId",
})
_DECISION_KEYS = frozenset({"schemaVersion", "eligible", "reason"})


class AcademicEligibilityValidationError(ValueError):
    """Raised only for malformed internal academic eligibility values."""


def _require_exact_keys(value: Mapping[str, object], keys: frozenset[str], name: str) -> None:
    if set(value) != keys:
        raise AcademicEligibilityValidationError(
            f"{name} key mismatch: missing={sorted(keys - set(value))}, "
            f"unknown={sorted(set(value) - keys)}"
        )


def _require_string_id(value: object, pattern: re.Pattern[str], field: str) -> None:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise AcademicEligibilityValidationError(f"{field} has invalid opaque ID form")


def _require_boolean(value: object, field: str) -> None:
    if type(value) is not bool:
        raise AcademicEligibilityValidationError(f"{field} must be boolean")


def validate_academic_feed_eligibility_input_view(input_view: Mapping[str, object]) -> None:
    if not isinstance(input_view, Mapping):
        raise AcademicEligibilityValidationError("academic eligibility input view must be an object")
    _require_exact_keys(input_view, _INPUT_KEYS, "academic eligibility input view")
    if input_view["schemaVersion"] != ACADEMIC_INPUT_SCHEMA_VERSION:
        raise AcademicEligibilityValidationError("unsupported academic eligibility input schemaVersion")
    _require_string_id(input_view["calendarEventId"], _EVENT_ID, "calendarEventId")
    _require_string_id(input_view["activeRevisionId"], _REVISION_ID, "activeRevisionId")
    _require_string_id(input_view["authorityRevisionId"], _REVISION_ID, "authorityRevisionId")
    if input_view["activeRevisionReviewState"] not in _REVIEW_STATES:
        raise AcademicEligibilityValidationError("unsupported activeRevisionReviewState")
    _require_boolean(input_view["hasValidNormalizedDate"], "hasValidNormalizedDate")
    _require_boolean(input_view["hasAuthoritativeOperationalDate"], "hasAuthoritativeOperationalDate")
    if input_view["representativeSourcePublicationStatus"] not in _PUBLICATION_STATUSES:
        raise AcademicEligibilityValidationError("unsupported representativeSourcePublicationStatus")
    if input_view["academicCalendarScopeId"] not in _SCOPES:
        raise AcademicEligibilityValidationError("unsupported academicCalendarScopeId")


def validate_academic_feed_eligibility_decision(decision: Mapping[str, object]) -> None:
    if not isinstance(decision, Mapping):
        raise AcademicEligibilityValidationError("academic eligibility decision must be an object")
    _require_exact_keys(decision, _DECISION_KEYS, "academic eligibility decision")
    if decision["schemaVersion"] != ACADEMIC_DECISION_SCHEMA_VERSION:
        raise AcademicEligibilityValidationError("unsupported academic eligibility decision schemaVersion")
    _require_boolean(decision["eligible"], "eligible")
    if decision["reason"] not in _REASONS:
        raise AcademicEligibilityValidationError("unsupported academic eligibility reason")


def _decision(eligible: bool, reason: str) -> dict[str, object]:
    decision: dict[str, object] = {
        "schemaVersion": ACADEMIC_DECISION_SCHEMA_VERSION,
        "eligible": eligible,
        "reason": reason,
    }
    validate_academic_feed_eligibility_decision(decision)
    return decision


def evaluate_academic_feed_eligibility(input_view: Mapping[str, object]) -> dict[str, object]:
    """Return the deterministic academic decision using the approved precedence."""
    validate_academic_feed_eligibility_input_view(input_view)
    review_state = input_view["activeRevisionReviewState"]
    if review_state == "requires_review":
        return _decision(False, "review_state_requires_review")
    if review_state != "auto_confirmed":
        return _decision(False, "review_state_unknown")
    if not input_view["hasValidNormalizedDate"]:
        return _decision(False, "invalid_normalized_date")
    if not input_view["hasAuthoritativeOperationalDate"]:
        return _decision(False, "missing_authoritative_operational_date")
    if input_view["representativeSourcePublicationStatus"] == "withheld":
        return _decision(False, "representative_source_withheld")
    return _decision(True, "eligible_active_revision_confirmed")


__all__ = [
    "ACADEMIC_DECISION_SCHEMA_VERSION", "ACADEMIC_INPUT_SCHEMA_VERSION",
    "AcademicEligibilityValidationError", "evaluate_academic_feed_eligibility",
    "validate_academic_feed_eligibility_decision", "validate_academic_feed_eligibility_input_view",
]
