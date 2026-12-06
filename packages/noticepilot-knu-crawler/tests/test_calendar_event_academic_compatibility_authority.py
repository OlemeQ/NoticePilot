from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "calendar-event-academic-compatibility-authority-draft-v1.json"
REGISTRY_MANIFEST = ROOT / "registry" / "s27c-v1" / "manifest.json"
ELIGIBILITY_POLICY = ROOT / "configs" / "noticepilot_feed_eligibility_policy.v0.2.json"
REFERENCE_SCHEMA = (
    ROOT.parents[1]
    / "docs"
    / "architecture"
    / "reference-schemas"
    / "calendar-event-academic-compatibility-authority-draft.v0.1.schema.json"
)


def derive_scopes(selected_campuses: list[str], campus_to_scope: dict[str, str], scope_order: list[str]) -> list[str]:
    """Reference-only derivation; it does not read or mutate a user profile."""
    selected = {campus_to_scope[campus] for campus in selected_campuses}
    return [scope_id for scope_id in scope_order if scope_id in selected]


def active_revision_review_state(event: dict[str, str], revisions: list[dict[str, object]]) -> str:
    active = [row for row in revisions if row["active"]]
    if len(active) != 1 or active[0]["revisionId"] != event["activeRevisionId"]:
        return "unknown"
    return str(active[0]["reviewState"])


def academic_eligibility(review_state: str, has_valid_date: bool, has_operational_date: bool) -> tuple[bool, str]:
    if review_state == "requires_review":
        return False, "review_state_requires_review"
    if review_state != "auto_confirmed":
        return False, "review_state_unknown"
    if not has_valid_date:
        return False, "invalid_normalized_date"
    if not has_operational_date:
        return False, "missing_authoritative_operational_date"
    return True, "eligible_active_revision_confirmed"


class CalendarEventAcademicCompatibilityAuthorityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_fixture_is_explicitly_reference_only_and_non_activating(self) -> None:
        schema = json.loads(REFERENCE_SCHEMA.read_text(encoding="utf-8"))
        self.assertEqual(
            self.fixture["schemaVersion"],
            "noticepilot.calendarEventAcademicCompatibilityAuthorityFixture.v1",
        )
        self.assertEqual(
            self.fixture["referenceSchema"],
            "noticepilot.calendarEventAcademicCompatibilityAuthorityDraft.v0.1",
        )
        self.assertEqual(
            schema["properties"]["schemaVersion"]["const"],
            self.fixture["referenceSchema"],
        )
        self.assertEqual(
            schema["properties"]["draftStatus"]["const"],
            "reference_only_not_runtime_or_persisted",
        )
        self.assertFalse(schema["properties"]["compatibilityGuards"]["properties"]["calendarEventMutationAuthorized"]["const"])
        self.assertFalse(schema["properties"]["compatibilityGuards"]["properties"]["subscriptionProfileChangeAuthorized"]["const"])
        self.assertFalse(schema["properties"]["compatibilityGuards"]["properties"]["persistedMigrationAuthorized"]["const"])
        self.assertFalse(schema["properties"]["compatibilityGuards"]["properties"]["feedOrIcsActivationAuthorized"]["const"])
        self.assertEqual(
            self.fixture["activation"],
            {
                "calendarEventMutationAuthorized": False,
                "subscriptionProfileChangeAuthorized": False,
                "persistedMigrationAuthorized": False,
                "feedOrIcsActivationAuthorized": False,
            },
        )

    def test_general_notice_default_and_s28_policy_remain_unchanged(self) -> None:
        defaults = self.fixture["domainDefaults"]
        policy = json.loads(ELIGIBILITY_POLICY.read_text(encoding="utf-8"))
        self.assertEqual(defaults["absentReconciliationDomain"], "general_notice")
        self.assertEqual(defaults["academicReconciliationDomain"], "official_academic_calendar")
        self.assertEqual(policy["schemaVersion"], defaults["generalNoticeS28PolicySchemaVersion"])
        self.assertEqual(
            policy["decisions"]["reviewStateAggregationMode"],
            defaults["generalNoticeReviewAggregationMode"],
        )

    def test_academic_scope_mapping_is_order_independent_and_deduplicated(self) -> None:
        scope = self.fixture["scopeDerivation"]
        actual = derive_scopes(scope["selectedCampuses"], scope["campusToScope"], scope["scopeOrder"])
        self.assertEqual(actual, scope["expectedScopeIds"])
        self.assertEqual(actual, list(dict.fromkeys(actual)))

    def test_active_revision_is_the_only_review_publication_authority(self) -> None:
        authority = self.fixture["activeRevisionAuthority"]
        review_state = active_revision_review_state(authority["calendarEvent"], authority["revisions"])
        self.assertEqual(review_state, "requires_review")
        self.assertNotEqual(review_state, authority["calendarEvent"]["candidateReviewState"])
        self.assertEqual(
            academic_eligibility(review_state, True, True),
            (authority["expectedEligible"], authority["expectedReason"]),
        )

    def test_authoritative_operational_date_is_an_independent_fail_closed_gate(self) -> None:
        date = self.fixture["operationalDateAuthority"]
        self.assertEqual(
            academic_eligibility("auto_confirmed", date["hasValidNormalizedDate"], date["hasAuthoritativeOperationalDate"]),
            (date["expectedEligible"], date["expectedReason"]),
        )

    def test_academic_eligibility_vocabulary_is_separate_from_existing_s28_reasons(self) -> None:
        schema = json.loads(REFERENCE_SCHEMA.read_text(encoding="utf-8"))
        vocabulary = self.fixture["academicEligibilityVocabulary"]
        properties = schema["properties"]["academicEligibility"]["properties"]
        self.assertEqual(list(properties)[:3], vocabulary["inputFields"])
        self.assertEqual(properties["decisionCode"]["enum"], vocabulary["decisionCodes"])
        self.assertNotIn("eligible_all_dimensions_matched", vocabulary["decisionCodes"])

    def test_full_provenance_and_zero_or_one_user_url_are_separate_contracts(self) -> None:
        projection = self.fixture["representativeSourceProjection"]
        links = projection["sourceLinks"]
        representative = [
            row for row in links if row["sourceLinkId"] == projection["representativeSourceLinkId"]
        ]
        user_urls = [projection["userFacingOfficialUrl"]] if projection["userFacingOfficialUrl"] else []
        self.assertEqual(len(links), projection["expectedInternalLinkCount"])
        self.assertEqual(len(representative), 1)
        self.assertEqual(len(user_urls), projection["expectedUserUrlCount"])
        self.assertLessEqual(len(user_urls), 1)
        self.assertEqual(projection["publicationStatus"], "withheld")

    def test_missing_unverified_and_split_rules_preserve_identity_only_where_proven(self) -> None:
        missing = self.fixture["missingUnverified"]["before"]
        observed = dict(missing)  # Internal observation: no semantic mutation.
        self.assertEqual(observed, missing)

        split = self.fixture["campusSplit"]
        self.assertEqual(split["baselineSuccessor"]["calendarEventId"], split["baseline"]["calendarEventId"])
        self.assertEqual(split["baselineSuccessor"]["uid"], split["baseline"]["uid"])
        self.assertEqual(split["baselineSuccessor"]["sequence"], split["baseline"]["sequence"] + 1)
        self.assertNotEqual(split["changedBranch"]["calendarEventId"], split["baseline"]["calendarEventId"])
        self.assertNotEqual(split["changedBranch"]["uid"], split["baseline"]["uid"])

    def test_s27_registry_baseline_counts_remain_unchanged(self) -> None:
        expected = self.fixture["baselineRegistry"]
        manifest = json.loads(REGISTRY_MANIFEST.read_text(encoding="utf-8"))
        counts = manifest["counts"]
        self.assertEqual(manifest["registryId"], expected["registryId"])
        self.assertEqual(counts["calendarEventCount"], expected["calendarEventCount"])
        self.assertEqual(counts["revisionCount"], expected["revisionCount"])
        self.assertEqual(counts["sourceLinkCount"], expected["sourceLinkCount"])
        self.assertEqual(counts["activeRevisionCount"], expected["activeRevisionCount"])

    def test_profile_and_migration_decisions_are_explicitly_creator_gated(self) -> None:
        migration = self.fixture["migrationAndRollback"]
        for field in ("subscriptionProfileVersion", "nullability", "backfill", "publicApi", "persistedMigration"):
            self.assertEqual(migration[field], "creator_approval_required")
        self.assertEqual(
            migration["rollback"],
            "disable_academic_adapter_without_mutating_general_notice_records",
        )


if __name__ == "__main__":
    unittest.main()
