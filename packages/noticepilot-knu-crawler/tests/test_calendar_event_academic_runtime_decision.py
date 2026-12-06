from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "calendar-event-academic-runtime-decision-v1.json"
REGISTRY_MANIFEST = ROOT / "registry" / "s27c-v1" / "manifest.json"
ELIGIBILITY_POLICY = ROOT / "configs" / "noticepilot_feed_eligibility_policy.v0.2.json"
ARCHITECTURE_ROOT = ROOT.parents[1] / "docs" / "architecture"
COMPATIBILITY_PLAN = ARCHITECTURE_ROOT / "official-academic-calendar-schema-compatibility-plan.md"
COMPATIBILITY_AUTHORITY = ARCHITECTURE_ROOT / "common-calendar-event-academic-compatibility-authority.md"
DECISION_SCHEMA = ARCHITECTURE_ROOT / "reference-schemas" / "calendar-event-academic-runtime-decision.v1.schema.json"
LEGACY_GENERAL_NOTICE_EVALUATOR_KEY = "generalNotice" + "Evaluator"
LEGACY_ACADEMIC_EVALUATOR_KEY = "academic" + "Evaluator"


def academic_eligibility(
    review_state: str,
    has_valid_normalized_date: bool,
    has_authoritative_operational_date: bool,
    representative_source_publication_status: str,
) -> tuple[bool, str]:
    """Reference-only decision helper; this is not production runtime code."""
    if review_state == "requires_review":
        return False, "review_state_requires_review"
    if review_state != "auto_confirmed":
        return False, "review_state_unknown"
    if not has_valid_normalized_date:
        return False, "invalid_normalized_date"
    if not has_authoritative_operational_date:
        return False, "missing_authoritative_operational_date"
    if representative_source_publication_status == "withheld":
        return False, "representative_source_withheld"
    return True, "eligible_active_revision_confirmed"


class CalendarEventAcademicRuntimeDecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.schema = json.loads(DECISION_SCHEMA.read_text(encoding="utf-8"))
        cls.policy = json.loads(ELIGIBILITY_POLICY.read_text(encoding="utf-8"))
        cls.manifest = json.loads(REGISTRY_MANIFEST.read_text(encoding="utf-8"))
        cls.compatibility_plan = COMPATIBILITY_PLAN.read_text(encoding="utf-8")
        cls.compatibility_authority = COMPATIBILITY_AUTHORITY.read_text(encoding="utf-8")

    def test_decision_is_approved_but_non_activating(self) -> None:
        self.assertEqual(self.fixture["decisionStatus"], "approved_for_constrained_implementation")
        self.assertEqual(self.schema["properties"]["decisionStatus"]["const"], self.fixture["decisionStatus"])
        self.assertEqual(
            self.fixture["activation"],
            {"runtimeImplementationStatus": "not_started", "runtimeActivation": False, "productionAuthorization": False},
        )

    def test_existing_strict_schema_versions_are_frozen(self) -> None:
        frozen = self.fixture["frozenContracts"]
        self.assertEqual(frozen["subscriptionProfile"], "noticepilot.subscriptionProfile.v0.1")
        self.assertEqual(frozen["calendarEventRevision"], "noticepilot.calendarEventRevision.v0.1")
        self.assertEqual(frozen["activeCalendarEventProjection"], "noticepilot.activeCalendarEventProjection.v0.1")
        self.assertEqual(frozen["feedEligibilityInputView"], "noticepilot.feedEligibilityInputView.v0.2")
        self.assertEqual(frozen["feedEligibilityDecision"], "noticepilot.feedEligibilityDecision.v0.2")
        self.assertFalse(frozen["generalNoticeMutationAuthorized"])
        self.assertIn(frozen["subscriptionProfile"], self.compatibility_plan)
        self.assertIn(frozen["calendarEventRevision"], self.compatibility_plan)

    def test_general_notice_omitted_domain_uses_existing_s28(self) -> None:
        scenario = self.fixture["deterministicScenarios"]["existingGeneralNotice"]
        self.assertEqual(scenario["domain"], "omitted")
        self.assertEqual(self.fixture["domainDispatch"]["missingDomainReadsAs"], "general_notice")
        self.assertEqual(scenario["expectedEvaluator"], "general_notice_s28_v0.2")
        self.assertEqual(
            self.fixture["domainDispatch"]["generalNoticeEligibilityInputSchema"],
            "noticepilot.feedEligibilityInputView.v0.2",
        )
        self.assertEqual(
            self.fixture["domainDispatch"]["academicEligibilityInputSchema"],
            "noticepilot.academicFeedEligibilityInputView.v0.1",
        )
        self.assertNotEqual(
            scenario["expectedEvaluator"],
            self.fixture["domainDispatch"]["generalNoticeEligibilityInputSchema"],
        )
        self.assertNotIn(LEGACY_GENERAL_NOTICE_EVALUATOR_KEY, self.fixture["domainDispatch"])
        self.assertNotIn(LEGACY_ACADEMIC_EVALUATOR_KEY, self.fixture["domainDispatch"])
        domain_dispatch_schema = self.schema["properties"]["domainDispatch"]
        self.assertNotIn(LEGACY_GENERAL_NOTICE_EVALUATOR_KEY, domain_dispatch_schema["properties"])
        self.assertNotIn(LEGACY_ACADEMIC_EVALUATOR_KEY, domain_dispatch_schema["properties"])
        self.assertEqual(self.policy["schemaVersion"], "noticepilot.feedEligibilityPolicy.v0.2")

    def test_academic_domain_requires_explicit_companion(self) -> None:
        storage = self.fixture["storageModel"]
        dispatch = self.fixture["domainDispatch"]
        self.assertEqual(storage["reconciliationDomain"], "official_academic_calendar")
        self.assertTrue(dispatch["academicDomainMustBeExplicit"])
        self.assertEqual(storage["generalNoticeCompanionCreation"], "none")
        self.assertIn("reconciliationDomain", storage["minimumFields"])
        self.assertIn("official_academic_calendar", self.compatibility_authority)

    def test_missing_companion_fails_closed(self) -> None:
        scenario = self.fixture["deterministicScenarios"]["missingCompanion"]
        self.assertEqual(scenario["companion"], "absent")
        self.assertEqual((scenario["expectedEligible"], scenario["expectedReason"]), (False, "review_state_unknown"))
        self.assertEqual(self.fixture["revisionAuthority"]["failClosedReason"], "review_state_unknown")

    def test_active_revision_mismatch_fails_closed(self) -> None:
        scenario = self.fixture["deterministicScenarios"]["revisionMismatch"]
        self.assertEqual(scenario["companion"], "revision_mismatch")
        self.assertEqual((scenario["expectedEligible"], scenario["expectedReason"]), (False, "review_state_unknown"))
        self.assertTrue(self.fixture["revisionAuthority"]["activeRevisionMatchRequired"])
        self.assertTrue(self.fixture["revisionAuthority"]["atomicCommitRequired"])

    def test_reason_precedence_is_deterministic(self) -> None:
        scenarios = self.fixture["deterministicScenarios"]
        expected_precedence = ["review_state_requires_review", "review_state_unknown", "invalid_normalized_date", "missing_authoritative_operational_date", "representative_source_withheld", "eligible_active_revision_confirmed"]
        self.assertEqual(self.fixture["eligibilityModel"]["reasonPrecedence"], expected_precedence)
        for name in ("eligibleAcademicEvent", "requiresReviewPrecedence", "invalidNormalizedDate", "missingOperationalAuthority", "representativeSourceWithheld"):
            scenario = scenarios[name]
            actual = academic_eligibility(
                scenario["reviewState"],
                scenario["hasValidNormalizedDate"],
                scenario["hasAuthoritativeOperationalDate"],
                scenario["representativeSourcePublicationStatus"],
            )
            self.assertEqual(actual, (scenario["expectedEligible"], scenario["expectedReason"]), name)

    def test_profile_and_public_api_remain_unauthorized(self) -> None:
        self.assertFalse(self.fixture["profileDecision"]["subscriptionProfileImplementationAuthorized"])
        authority = self.fixture["implementationAuthority"]
        self.assertFalse(authority["subscriptionProfileChangeAuthorized"])
        self.assertFalse(authority["publicApiChangeAuthorized"])
        self.assertIn("subscription_profile_public_payload", self.fixture["publicSurfaceDecision"]["unchangedBoundaries"])

    def test_no_existing_record_backfill_is_authorized(self) -> None:
        migration = self.fixture["migrationDecision"]
        self.assertEqual(migration["existingCalendarEventMigration"], "none")
        self.assertEqual(migration["existingCalendarEventRevisionMigration"], "none")
        self.assertEqual(migration["existingSubscriptionProfileMigration"], "none")
        self.assertEqual(migration["existingFeedEligibilityFixtureMigration"], "none")
        self.assertEqual(migration["existingRegistryBackfill"], "none")
        self.assertFalse(self.fixture["implementationAuthority"]["existingRecordBackfillAuthorized"])

    def test_rollback_preserves_general_notice_and_identity(self) -> None:
        rollback = self.fixture["deterministicScenarios"]["rollback"]
        self.assertEqual(
            rollback,
            {"academicDispatcher": "disabled", "generalNoticeRoute": "unchanged_s28_v0.2", "companionRecords": "retained_inert", "identityMutation": "none"},
        )
        prohibited = self.fixture["rollbackDecision"]["prohibitedMutations"]
        for mutation in ("opaque_calendar_event_id_change", "uid_reuse", "uid_reissue", "sequence_decrease", "general_notice_record_rewrite"):
            self.assertIn(mutation, prohibited)

    def test_registry_baseline_counts_remain_unchanged(self) -> None:
        expected = self.fixture["baselineRegistry"]
        counts = self.manifest["counts"]
        self.assertEqual(counts["calendarEventCount"], expected["calendarEventCount"])
        self.assertEqual(counts["revisionCount"], expected["revisionCount"])
        self.assertEqual(counts["sourceLinkCount"], expected["sourceLinkCount"])
        self.assertEqual(counts["activeRevisionCount"], expected["activeRevisionCount"])


if __name__ == "__main__":
    unittest.main()
