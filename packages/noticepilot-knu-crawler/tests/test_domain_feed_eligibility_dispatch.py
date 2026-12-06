from __future__ import annotations

import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from noticepilot_feed_eligibility import (
    FeedEligibilityError,
    FeedEligibilityEvaluator,
    build_eligibility_input_views,
    get_approved_modes,
    load_feed_eligibility_policy,
)
from noticepilot_subscription_profile import load_canonical_board_map, load_profile_examples
from runtime.domain_feed_eligibility_dispatch import (
    UnsupportedReconciliationDomainError,
    dispatch_feed_eligibility,
)

FIXTURE = ROOT / "tests" / "fixtures" / "academic-feed-eligibility-v0.1.json"
POLICY = ROOT / "configs" / "noticepilot_feed_eligibility_policy.v0.2.json"


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class DomainFeedEligibilityDispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.academic_payload = {
            "calendarEvent": fixture["calendarEvent"],
            "revisions": [fixture["revision"]],
            "authorityRecords": [fixture["authorityBase"]],
        }
        board_map = load_canonical_board_map(ROOT / "configs" / "knu_board_registry.v0.2.json")
        cls.student, _ = load_profile_examples(
            ROOT / "configs" / "subscription_profile_contract_examples.v0.1.json",
            canonical_board_map=board_map,
        )
        policy = load_feed_eligibility_policy(POLICY)
        cls.source_match_mode, cls.review_aggregation_mode = get_approved_modes(policy)
        cls.views = build_eligibility_input_views(ROOT)

    def _general_payload(self, input_view: dict[str, object]) -> dict[str, object]:
        return {
            "profile": self.student,
            "inputView": input_view,
            "sourceMatchMode": self.source_match_mode,
            "reviewAggregationMode": self.review_aggregation_mode,
        }

    def test_existing_s28_fixture_direct_and_dispatch_are_exactly_equal(self) -> None:
        evaluator = FeedEligibilityEvaluator(
            source_match_mode=self.source_match_mode,
            review_aggregation_mode=self.review_aggregation_mode,
        )
        for input_view in self.views:
            with self.subTest(calendar_event_id=input_view["calendarEventId"]):
                direct = evaluator.evaluate(self.student, input_view).to_dict()
                omitted = dispatch_feed_eligibility(
                    reconciliation_domain=None,
                    payload=self._general_payload(input_view),
                )
                explicit = dispatch_feed_eligibility(
                    reconciliation_domain="general_notice",
                    payload=self._general_payload(input_view),
                )
                self.assertEqual(omitted, direct)
                self.assertEqual(explicit, direct)
                self.assertEqual(canonical_json(omitted), canonical_json(direct))
                self.assertEqual(canonical_json(explicit), canonical_json(direct))

    def test_general_notice_invalid_input_preserves_s28_exception_semantics(self) -> None:
        invalid_view = deepcopy(self.views[0])
        invalid_view["schemaVersion"] = "noticepilot.invalid.v0.2"
        evaluator = FeedEligibilityEvaluator(
            source_match_mode=self.source_match_mode,
            review_aggregation_mode=self.review_aggregation_mode,
        )
        with self.assertRaises(FeedEligibilityError) as direct:
            evaluator.evaluate(self.student, invalid_view)
        with self.assertRaises(type(direct.exception)):
            dispatch_feed_eligibility(
                reconciliation_domain=None,
                payload=self._general_payload(invalid_view),
            )

    def test_unknown_domain_raises_without_calling_either_evaluator(self) -> None:
        module = "runtime.domain_feed_eligibility_dispatch"
        with patch(f"{module}.evaluate_general_notice_s28") as general, patch(
            f"{module}.evaluate_academic_calendar_event_eligibility"
        ) as academic:
            for domain in ("unknown", "unsupported", "", "board-714"):
                with self.subTest(domain=domain), self.assertRaises(UnsupportedReconciliationDomainError):
                    dispatch_feed_eligibility(
                        reconciliation_domain=domain,
                        payload=self._general_payload(self.views[0]),
                    )
        general.assert_not_called()
        academic.assert_not_called()

    def test_general_and_academic_routes_are_mutually_exclusive(self) -> None:
        module = "runtime.domain_feed_eligibility_dispatch"
        with patch(f"{module}.evaluate_general_notice_s28", return_value={"general": True}) as general, patch(
            f"{module}.evaluate_academic_calendar_event_eligibility", return_value={"academic": True}
        ) as academic:
            self.assertEqual(
                dispatch_feed_eligibility(
                    reconciliation_domain="general_notice",
                    payload=self._general_payload(self.views[0]),
                ),
                {"general": True},
            )
            general.assert_called_once()
            academic.assert_not_called()
        with patch(f"{module}.evaluate_general_notice_s28", return_value={"general": True}) as general, patch(
            f"{module}.evaluate_academic_calendar_event_eligibility", return_value={"academic": True}
        ) as academic:
            self.assertEqual(
                dispatch_feed_eligibility(
                    reconciliation_domain="official_academic_calendar",
                    payload=deepcopy(self.academic_payload),
                ),
                {"academic": True},
            )
            academic.assert_called_once()
            general.assert_not_called()

    def test_academic_dispatch_never_falls_back_to_general_s28(self) -> None:
        payload = deepcopy(self.academic_payload)
        payload["authorityRecords"] = []
        module = "runtime.domain_feed_eligibility_dispatch"
        with patch(f"{module}.evaluate_general_notice_s28") as general:
            decision = dispatch_feed_eligibility(
                reconciliation_domain="official_academic_calendar",
                payload=payload,
            )
        general.assert_not_called()
        self.assertEqual((decision["eligible"], decision["reason"]), (False, "review_state_unknown"))


if __name__ == "__main__":
    unittest.main()
