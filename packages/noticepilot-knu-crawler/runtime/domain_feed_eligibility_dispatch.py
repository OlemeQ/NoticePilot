"""Internal, mutually exclusive reconciliation-domain eligibility dispatch."""
from __future__ import annotations

from typing import Mapping

from noticepilot_feed_eligibility import FeedEligibilityEvaluator, validate_eligibility_input_view
from runtime.academic_revision_authority_adapter import evaluate_academic_calendar_event_eligibility


class UnsupportedReconciliationDomainError(ValueError):
    """The caller must choose a recognized reconciliation domain explicitly."""


def evaluate_general_notice_s28(payload: Mapping[str, object]) -> dict[str, object]:
    """Invoke the unchanged S28 evaluator from an explicit internal context.

    S28 evaluates a profile and an input view.  This dispatcher keeps those
    existing inputs intact in ``payload`` rather than creating a new general
    notice decision format.
    """
    required = {"profile", "inputView", "sourceMatchMode", "reviewAggregationMode"}
    if set(payload) != required:
        raise ValueError("general notice dispatch payload keys are not exact")
    profile = payload["profile"]
    input_view = payload["inputView"]
    if not isinstance(profile, Mapping) or not isinstance(input_view, Mapping):
        raise ValueError("general notice profile and inputView must be objects")
    validate_eligibility_input_view(input_view)
    evaluator = FeedEligibilityEvaluator(
        source_match_mode=payload["sourceMatchMode"],
        review_aggregation_mode=payload["reviewAggregationMode"],
    )
    return evaluator.evaluate(profile, input_view).to_dict()


def dispatch_feed_eligibility(
    *,
    reconciliation_domain: str | None,
    payload: Mapping[str, object],
) -> Mapping[str, object]:
    """Select exactly one evaluator; academic failure never falls back to S28."""
    if reconciliation_domain is None or reconciliation_domain == "general_notice":
        return evaluate_general_notice_s28(payload)
    if reconciliation_domain == "official_academic_calendar":
        required = {"calendarEvent", "revisions", "authorityRecords"}
        if set(payload) != required:
            raise ValueError("academic dispatch payload keys are not exact")
        calendar_event = payload["calendarEvent"]
        revisions = payload["revisions"]
        authority_records = payload["authorityRecords"]
        if not isinstance(calendar_event, Mapping) or not isinstance(revisions, list) or not isinstance(authority_records, list):
            raise ValueError("academic dispatch payload has invalid context types")
        return evaluate_academic_calendar_event_eligibility(
            calendar_event=calendar_event,
            revisions=revisions,
            authority_records=authority_records,
        )
    raise UnsupportedReconciliationDomainError(
        f"unsupported reconciliation domain: {reconciliation_domain!r}"
    )


__all__ = [
    "UnsupportedReconciliationDomainError", "dispatch_feed_eligibility",
    "evaluate_general_notice_s28",
]
