from __future__ import annotations

import json
import unittest
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qsl, urlparse


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "academic-schedule-contract-v1.json"
SENSITIVE_QUERY_KEYS = {"auth", "email", "key", "session", "token", "user"}


def derive_scope_ids(selected_campuses: list[str], mapping: dict[str, str], scope_order: list[str]) -> list[str]:
    """Reference-only contract validator; this is not runtime profile handling."""
    selected_scopes = {mapping[campus] for campus in selected_campuses}
    return [scope_id for scope_id in scope_order if scope_id in selected_scopes]


def review_eligibility(active_revision_review_state: str) -> tuple[bool, str]:
    """Reference-only check that active revision state is the authority."""
    if active_revision_review_state == "auto_confirmed":
        return True, "eligible_active_revision_confirmed"
    if active_revision_review_state == "requires_review":
        return False, "review_state_requires_review"
    return False, "review_state_unknown"


def date_eligibility(has_valid_normalized_date: bool, has_authoritative_operational_date: bool) -> tuple[bool, str]:
    if not has_valid_normalized_date:
        return False, "invalid_normalized_date"
    if not has_authoritative_operational_date:
        return False, "missing_authoritative_operational_date"
    return True, "eligible_authoritative_operational_date"


def publish_safe_url(raw_url: str, safe_fallback_url: str | None, allowlisted_query_keys: list[str]) -> str | None:
    parsed = urlparse(raw_url)
    query_items = parse_qsl(parsed.query, keep_blank_values=True)
    query_keys = {key.lower() for key, _ in query_items}
    has_sensitive_key = bool(query_keys & SENSITIVE_QUERY_KEYS)
    has_unallowlisted_query = bool(query_keys - set(allowlisted_query_keys))
    has_high_entropy_value = any(
        len(value) >= 24 and value.replace("-", "").replace("_", "").isalnum()
        for _, value in query_items
    )
    if has_sensitive_key or has_unallowlisted_query or has_high_entropy_value:
        return safe_fallback_url
    return raw_url


def apply_missing_unverified(active_event: dict[str, object]) -> dict[str, object]:
    """The internal observation is intentionally non-mutating for ICS identity state."""
    return deepcopy(active_event)


def project_representative_url(source_links: list[dict[str, str]], representative_source_link_id: str) -> list[str]:
    representative = [
        row["url"] for row in source_links if row["sourceLinkId"] == representative_source_link_id
    ]
    if len(representative) != 1:
        raise ValueError("Expected exactly one representative source link.")
    return representative


def split_branch_identity(baseline_event: dict[str, object], branch: dict[str, object]) -> dict[str, object]:
    if branch["isBaselineSuccessor"]:
        return {
            "calendarEventId": baseline_event["calendarEventId"],
            "uid": baseline_event["uid"],
            "sequence": baseline_event["sequence"] + 1,
        }
    return {
        "calendarEventId": branch["expectedCalendarEventId"],
        "uid": branch["expectedUid"],
        "sequence": 0,
    }


class AcademicScheduleContractFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_fixture_schema_version_is_explicit(self) -> None:
        self.assertEqual(
            self.fixture["schemaVersion"],
            "noticepilot.academicScheduleContractFixture.v1",
        )

    def test_campus_scope_mapping_is_deterministic_and_deduplicated(self) -> None:
        fixture = self.fixture["scopeDerivation"]
        for case in fixture["cases"]:
            actual = derive_scope_ids(
                case["selectedCampuses"],
                fixture["campusToScope"],
                fixture["scopeOrder"],
            )
            self.assertEqual(actual, case["expectedScopeIds"])
            self.assertEqual(actual, list(dict.fromkeys(actual)))

    def test_active_revision_review_state_overrides_candidate_aggregation_and_fails_closed(self) -> None:
        for case in self.fixture["reviewAuthority"]["cases"]:
            actual = review_eligibility(case["activeRevisionReviewState"])
            self.assertEqual(actual, (case["expectedEligible"], case["expectedReason"]))

    def test_valid_normalized_date_without_operational_authority_is_excluded(self) -> None:
        fixture = self.fixture["dateAuthority"]
        actual = date_eligibility(
            fixture["hasValidNormalizedDate"],
            fixture["hasAuthoritativeOperationalDate"],
        )
        self.assertEqual(actual, (fixture["expectedEligible"], fixture["expectedReason"]))

    def test_missing_unverified_preserves_digest_uid_and_sequence(self) -> None:
        active_event = self.fixture["missingUnverified"]["activeEvent"]
        observed_event = apply_missing_unverified(active_event)
        self.assertEqual(self.fixture["missingUnverified"]["observation"], "missing_unverified")
        self.assertEqual(observed_event["icsDigest"], active_event["icsDigest"])
        self.assertEqual(observed_event["uid"], active_event["uid"])
        self.assertEqual(observed_event["sequence"], active_event["sequence"])
        self.assertEqual(observed_event, active_event)
        self.assertIsNot(observed_event, active_event)

    def test_all_source_links_are_retained_while_user_projection_has_one_url(self) -> None:
        fixture = self.fixture["sourceProjection"]
        source_urls = [row["url"] for row in fixture["sourceLinks"]]
        self.assertEqual(len(source_urls), 3)
        self.assertEqual(len(set(source_urls)), 3)
        user_urls = project_representative_url(
            fixture["sourceLinks"], fixture["representativeSourceLinkId"]
        )
        self.assertEqual(user_urls, fixture["expectedUserUrls"])
        self.assertLessEqual(len(user_urls), 1)

    def test_unsafe_or_ambiguous_urls_fall_back_or_are_omitted(self) -> None:
        for case in self.fixture["urlPublication"]["cases"]:
            actual = publish_safe_url(
                case["rawUrl"],
                case["safeFallbackUrl"],
                case["allowlistedQueryKeys"],
            )
            self.assertEqual(actual, case["expectedUserUrl"])

    def test_gangneung_wonju_split_retains_only_the_baseline_branch_uid(self) -> None:
        fixture = self.fixture["campusSplit"]
        baseline = fixture["baselineEvent"]
        results = [split_branch_identity(baseline, branch) for branch in fixture["branches"]]
        self.assertEqual(
            results[0],
            {
                "calendarEventId": fixture["branches"][0]["expectedCalendarEventId"],
                "uid": fixture["branches"][0]["expectedUid"],
                "sequence": fixture["branches"][0]["expectedSequence"],
            },
        )
        self.assertEqual(
            results[1],
            {
                "calendarEventId": fixture["branches"][1]["expectedCalendarEventId"],
                "uid": fixture["branches"][1]["expectedUid"],
                "sequence": fixture["branches"][1]["expectedSequence"],
            },
        )
        self.assertEqual(results[0]["uid"], baseline["uid"])
        self.assertNotEqual(results[1]["uid"], baseline["uid"])


if __name__ == "__main__":
    unittest.main()
