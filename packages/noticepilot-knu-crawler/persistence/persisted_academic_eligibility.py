"""Evaluate persisted academic context through the unchanged domain dispatcher."""
from __future__ import annotations

from typing import Mapping

from runtime.domain_feed_eligibility_dispatch import dispatch_feed_eligibility


def evaluate_persisted_academic_eligibility(context: Mapping[str, object]) -> Mapping[str, object]:
    return dispatch_feed_eligibility(
        reconciliation_domain="official_academic_calendar",
        payload={
            "calendarEvent": context["calendarEvent"],
            "revisions": context["revisions"],
            "authorityRecords": context["authorityRecords"],
        },
    )
