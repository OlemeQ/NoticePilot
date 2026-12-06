from __future__ import annotations

import unittest
import copy
from pathlib import Path

from noticepilot_academic_term_bundle_policy import (
    AcademicTermBundlePolicyValidationError,
    EVENT_SIDE_BUNDLES,
    USER_SUBSCRIPTION_BUNDLES,
    evaluate_academic_term_bundle,
    load_academic_term_bundle_policy,
)


ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "configs" / "academic_term_bundle_policy.v0.1.json"


class AcademicTermBundlePolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.policy = load_academic_term_bundle_policy(POLICY)

    def test_explicit_policy_covers_required_term_and_bundle_cases(self) -> None:
        cases = {
            ("spring_registration", "spring"): ("spring", "spring_summer"),
            ("spring_tuition_payment", "spring"): ("spring", "spring_summer"),
            ("spring_open", "spring"): ("spring", "spring_summer"),
            ("spring_close", "spring"): ("spring", "spring_summer"),
            ("summer_session", "summer"): ("summer", "spring_summer"),
            ("fall_registration", "fall"): ("fall", "fall_winter"),
            ("fall_tuition_payment", "fall"): ("fall", "fall_winter"),
            ("fall_open", "fall"): ("fall", "fall_winter"),
            ("fall_close", "fall"): ("fall", "fall_winter"),
            ("winter_session", "winter"): ("winter", "fall_winter"),
        }
        for (code, phase), (term, event_bundle) in cases.items():
            result = evaluate_academic_term_bundle(
                self.policy,
                {"semanticEventCode": code, "academicPhase": phase, "termEvidence": [phase]},
            )
            self.assertEqual(result["status"], "resolved", code)
            self.assertEqual(result["primaryTerm"], term, code)
            self.assertEqual(result["eventBundle"], event_bundle, code)
            self.assertTrue(result["autoActivationEligible"], code)

    def test_ambiguous_or_unverified_both_membership_fails_closed(self) -> None:
        ambiguous = evaluate_academic_term_bundle(
            self.policy,
            {"semanticEventCode": "winter_session", "academicPhase": "winter", "termEvidence": ["winter"], "warningCodes": ["ambiguous_term_evidence"]},
        )
        both = evaluate_academic_term_bundle(
            self.policy,
            {"semanticEventCode": "academic_year_shared", "academicPhase": "both", "termEvidence": ["both"]},
        )
        expected = {"status": "insufficient_bundle_evidence", "autoActivationEligible": False}
        self.assertEqual(ambiguous, expected)
        self.assertEqual(both, expected)

    def test_rejects_malformed_nested_policy_items_with_domain_error(self) -> None:
        malformed = copy.deepcopy(self.policy)
        malformed["rules"][0]["semanticMarkers"] = ["spring", 7]
        with self.assertRaises(AcademicTermBundlePolicyValidationError):
            load_academic_term_bundle_policy(malformed)

    def test_rejects_malformed_scalar_enums_with_domain_error(self) -> None:
        for field, value in (("primaryTerm", ["spring"]), ("subscriptionBundle", {"spring_summer": True})):
            malformed = copy.deepcopy(self.policy)
            malformed["rules"][0][field] = value
            with self.assertRaises(AcademicTermBundlePolicyValidationError):
                load_academic_term_bundle_policy(malformed)

    def test_rejects_both_as_a_user_subscription_bundle(self) -> None:
        malformed = copy.deepcopy(self.policy)
        malformed["rules"][0]["subscriptionBundle"] = "both"
        with self.assertRaises(AcademicTermBundlePolicyValidationError):
            load_academic_term_bundle_policy(malformed)
        self.assertNotIn("both", USER_SUBSCRIPTION_BUNDLES)
        self.assertIn("both", EVENT_SIDE_BUNDLES)

    def test_month_alone_or_unknown_evidence_fails_closed(self) -> None:
        month_only = evaluate_academic_term_bundle(
            self.policy,
            {"semanticEventCode": "unknown", "academicPhase": "unknown", "termEvidence": [], "normalizedStart": "2026-02-01"},
        )
        self.assertEqual(month_only, {"status": "insufficient_bundle_evidence", "autoActivationEligible": False})

    def test_requires_explicit_marker_evidence(self) -> None:
        missing_marker = evaluate_academic_term_bundle(
            self.policy,
            {"semanticEventCode": "spring_registration", "academicPhase": "spring", "termEvidence": []},
        )
        self.assertEqual(missing_marker, {"status": "insufficient_bundle_evidence", "autoActivationEligible": False})


if __name__ == "__main__":
    unittest.main()
