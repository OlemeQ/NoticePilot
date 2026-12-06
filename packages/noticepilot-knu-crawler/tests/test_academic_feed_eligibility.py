from __future__ import annotations

import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.academic_feed_eligibility import evaluate_academic_feed_eligibility
from runtime.academic_revision_authority_adapter import evaluate_academic_calendar_event_eligibility

FIXTURE = ROOT / "tests" / "fixtures" / "academic-feed-eligibility-v0.1.json"


class AcademicFeedEligibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.input_view = fixture["academicInputBase"]
        cls.calendar_event = fixture["calendarEvent"]
        cls.revision = fixture["revision"]
        cls.authority = fixture["authorityBase"]

    def test_pure_evaluator_reason_precedence_and_nonblocking_statuses(self) -> None:
        cases = [
            ({}, True, "eligible_active_revision_confirmed"),
            ({"representativeSourcePublicationStatus": "published_safe_list_fallback"}, True, "eligible_active_revision_confirmed"),
            ({"representativeSourcePublicationStatus": "absent"}, True, "eligible_active_revision_confirmed"),
            ({"representativeSourcePublicationStatus": "withheld"}, False, "representative_source_withheld"),
            ({"activeRevisionReviewState": "requires_review", "hasValidNormalizedDate": False, "hasAuthoritativeOperationalDate": False, "representativeSourcePublicationStatus": "withheld"}, False, "review_state_requires_review"),
            ({"activeRevisionReviewState": "unknown"}, False, "review_state_unknown"),
            ({"hasValidNormalizedDate": False, "hasAuthoritativeOperationalDate": False, "representativeSourcePublicationStatus": "withheld"}, False, "invalid_normalized_date"),
            ({"hasAuthoritativeOperationalDate": False, "representativeSourcePublicationStatus": "withheld"}, False, "missing_authoritative_operational_date"),
        ]
        for changes, expected_eligible, expected_reason in cases:
            with self.subTest(changes=changes):
                input_view = deepcopy(self.input_view)
                input_view.update(changes)
                self.assertEqual(
                    evaluate_academic_feed_eligibility(input_view),
                    {
                        "schemaVersion": "noticepilot.academicFeedEligibilityDecision.v0.1",
                        "eligible": expected_eligible,
                        "reason": expected_reason,
                    },
                )

    def test_adapter_uses_matching_active_revision_and_companion(self) -> None:
        self.assertEqual(
            evaluate_academic_calendar_event_eligibility(
                calendar_event=self.calendar_event,
                revisions=[self.revision],
                authority_records=[self.authority],
            )["reason"],
            "eligible_active_revision_confirmed",
        )

    def test_adapter_fails_closed_for_missing_or_duplicate_companion(self) -> None:
        for authorities in ([], [self.authority, deepcopy(self.authority)]):
            with self.subTest(authority_count=len(authorities)):
                decision = evaluate_academic_calendar_event_eligibility(
                    calendar_event=self.calendar_event,
                    revisions=[self.revision],
                    authority_records=authorities,
                )
                self.assertEqual((decision["eligible"], decision["reason"]), (False, "review_state_unknown"))

    def test_adapter_fails_closed_for_revision_and_event_reference_mismatches(self) -> None:
        wrong_authority_revision = deepcopy(self.authority)
        wrong_authority_revision["calendarEventRevisionId"] = "evrev_cccccccccccccccccccccccccccccccc"
        wrong_event_authority = deepcopy(self.authority)
        wrong_event_authority["calendarEventId"] = "evt_cccccccccccccccccccccccccccccccc"
        wrong_revision_event = deepcopy(self.revision)
        wrong_revision_event["calendarEventId"] = "evt_cccccccccccccccccccccccccccccccc"
        cases = [
            ([self.revision], [wrong_authority_revision]),
            ([self.revision], [wrong_event_authority]),
            ([wrong_revision_event], [self.authority]),
            ([], [self.authority]),
            ([self.revision, deepcopy(self.revision)], [self.authority]),
        ]
        for revisions, authorities in cases:
            with self.subTest(revisions=len(revisions), authorities=len(authorities)):
                decision = evaluate_academic_calendar_event_eligibility(
                    calendar_event=self.calendar_event,
                    revisions=revisions,
                    authority_records=authorities,
                )
                self.assertEqual((decision["eligible"], decision["reason"]), (False, "review_state_unknown"))

    def test_adapter_fails_closed_for_invalid_or_incomplete_companion(self) -> None:
        invalid = deepcopy(self.authority)
        invalid.pop("reviewState")
        bad_domain = deepcopy(self.authority)
        bad_domain["reconciliationDomain"] = "general_notice"
        for authority in (invalid, bad_domain):
            with self.subTest(authority=authority):
                decision = evaluate_academic_calendar_event_eligibility(
                    calendar_event=self.calendar_event,
                    revisions=[self.revision],
                    authority_records=[authority],
                )
                self.assertEqual((decision["eligible"], decision["reason"]), (False, "review_state_unknown"))

    def test_adapter_fails_closed_for_invalid_representative_source_combinations(self) -> None:
        valid_source_link_id = "evsrc_cccccccccccccccccccccccccccccccc"
        invalid_cases = [
            ("published_official_url", None),
            ("published_safe_list_fallback", None),
            ("withheld", None),
            ("absent", valid_source_link_id),
            ("published_official_url", "anything"),
        ]
        for status, source_link_id in invalid_cases:
            with self.subTest(status=status, source_link_id=source_link_id):
                authority = deepcopy(self.authority)
                authority["representativeSourcePublicationStatus"] = status
                authority["representativeSourceLinkId"] = source_link_id
                decision = evaluate_academic_calendar_event_eligibility(
                    calendar_event=self.calendar_event,
                    revisions=[self.revision],
                    authority_records=[authority],
                )
                self.assertEqual((decision["eligible"], decision["reason"]), (False, "review_state_unknown"))


if __name__ == "__main__":
    unittest.main()
