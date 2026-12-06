from __future__ import annotations

import copy
import unittest
from pathlib import Path

from noticepilot_academic_parent_matching import (
    AcademicParentMatchResult,
    match_academic_capture_item,
    normalize_academic_title,
)
from noticepilot_academic_parent_schedule import load_academic_parent_schedule, parent_row_id
from noticepilot_academic_term_bundle_policy import load_academic_term_bundle_policy
from noticepilot_postgres_persistence import canonical_sha256


ROOT = Path(__file__).resolve().parents[1]
PARENT_SCHEDULE = ROOT / "configs" / "academic_parent_schedules" / "knu_2026_academic_calendar.v0.1.json"
TERM_POLICY = ROOT / "configs" / "academic_term_bundle_policy.v0.1.json"


class AcademicParentMatchingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schedule = load_academic_parent_schedule(PARENT_SCHEDULE)
        cls.policy = load_academic_term_bundle_policy(TERM_POLICY)

    def _item(self, **overrides: object) -> dict[str, object]:
        item: dict[str, object] = {
            "captureItemIdentity": "accliveitem_0123456789abcdef0123456789abcdef",
            "institutionId": "kangwon.ac.kr",
            "boardId": "714",
            "pstSn": "991",
            "academicScopeId": "chuncheon_samcheok",
            "sourceUrl": "https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991",
            "sourceRecord": {
                "ttl": "1학기 수강신청",
                "etc1Cn": "2026-02-23",
                "etc3Cn": "2026-02-25",
            },
        }
        item.update(overrides)
        return item

    def _match(self, **overrides: object) -> AcademicParentMatchResult:
        return match_academic_capture_item(
            capture_item=self._item(**overrides),
            parent_schedule=self.schedule,
            term_bundle_policy=self.policy,
        )

    def test_exact_match_is_auto_confirmed_from_parent_membership_only(self) -> None:
        result = self._match()
        self.assertEqual(result.status, "exact_match")
        self.assertEqual(result.academic_year, 2026)
        self.assertEqual(result.academic_scope_id, "chuncheon_samcheok")
        self.assertEqual(result.primary_term, "spring")
        self.assertEqual(result.subscription_bundle, "spring_summer")
        self.assertEqual(result.review_state, "auto_confirmed")
        self.assertTrue(result.auto_activation_eligible)
        self.assertEqual(result.publication_state, "published_official_url")
        self.assertEqual(result.representative_url, self._item()["sourceUrl"])
        self.assertNotIn("academicYear", result.evidence["captureItem"])
        self.assertNotIn("searchYear", result.evidence["captureItem"])

    def test_strict_extension_is_eligible_and_warns(self) -> None:
        result = self._match(sourceRecord={"ttl": "1학기 수강신청", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-26"})
        self.assertEqual(result.status, "strict_extension_match")
        self.assertEqual(result.operational_end, "2026-02-26")
        self.assertIn("parent_schedule_end_extended", result.warnings)
        self.assertEqual(result.review_state, "auto_confirmed")
        self.assertTrue(result.auto_activation_eligible)

    def test_exact_and_extension_require_an_auto_eligible_term_rule(self) -> None:
        requires_review_policy = copy.deepcopy(self.policy)
        requires_review_policy["rules"][0]["requiresReview"] = True
        exact = match_academic_capture_item(
            capture_item=self._item(), parent_schedule=self.schedule,
            term_bundle_policy=requires_review_policy,
        )
        extension = match_academic_capture_item(
            capture_item=self._item(sourceRecord={
                "ttl": "1학기 수강신청", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-26",
            }),
            parent_schedule=self.schedule, term_bundle_policy=requires_review_policy,
        )
        for result in (exact, extension):
            self.assertEqual(result.status, "insufficient_bundle_evidence")
            self.assertEqual(result.review_state, "requires_review")
            self.assertFalse(result.auto_activation_eligible)
            self.assertEqual(result.parent_row_id, self.schedule["rows"][0]["parentRowId"])
            self.assertEqual(result.primary_term, "spring")
            self.assertEqual(result.subscription_bundle, "spring_summer")

    def test_live_correction_is_review_only_for_range_title_start_or_marker(self) -> None:
        for source_record in (
            {"ttl": "1학기 수강신청", "etc1Cn": "2026-02-22", "etc3Cn": "2026-02-25"},
            {"ttl": "1학기 수강신청 변경", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-25"},
            {"ttl": "1학기 수강신청", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-24"},
            {"ttl": "알 수 없는 제목 정정", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-25"},
        ):
            result = self._match(sourceRecord=source_record)
            self.assertEqual(result.status, "live_correction_match")
            self.assertEqual(result.review_state, "requires_review")
            self.assertFalse(result.auto_activation_eligible)

    def test_unique_same_date_material_title_correction_retains_parent_evidence(self) -> None:
        result = self._match(sourceRecord={
            "ttl": "수강신청 접수 안내", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-25",
        })
        parent_row = self.schedule["rows"][0]
        self.assertEqual(result.status, "live_correction_match")
        self.assertEqual(result.parent_document_id, "knu-academic-calendar-2026")
        self.assertEqual(result.parent_row_id, parent_row["parentRowId"])
        self.assertEqual(result.academic_year, 2026)
        self.assertEqual(result.primary_term, "spring")
        self.assertEqual(result.subscription_bundle, "spring_summer")
        self.assertEqual(result.evidence["parentRow"]["parentRowId"], parent_row["parentRowId"])
        self.assertFalse(result.auto_activation_eligible)
        self.assertEqual(result.review_state, "requires_review")

    def test_unique_title_row_outranks_an_unrelated_same_date_row_for_correction(self) -> None:
        result = self._match(sourceRecord={
            "ttl": "1학기 수강신청", "etc1Cn": "2026-02-24", "etc3Cn": "2026-02-27",
        })
        title_row = self.schedule["rows"][0]
        unrelated_date_row = self.schedule["rows"][1]
        self.assertEqual(result.status, "live_correction_match")
        self.assertEqual(result.parent_row_id, title_row["parentRowId"])
        self.assertNotEqual(result.parent_row_id, unrelated_date_row["parentRowId"])
        self.assertEqual(result.primary_term, "spring")
        self.assertFalse(result.auto_activation_eligible)

    def test_exact_and_extension_require_persisted_item_identity_and_native_pst_sn(self) -> None:
        extension_record = {"ttl": "1학기 수강신청", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-26"}
        for overrides in (
            {"captureItemIdentity": None},
            {"captureItemIdentity": "not-a-persisted-item-id"},
            {"pstSn": None},
            {"pstSn": "not-a-pst-sn"},
        ):
            for source_record in (
                {"ttl": "1학기 수강신청", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-25"},
                extension_record,
            ):
                result = self._match(sourceRecord=source_record, **overrides)
                self.assertEqual(result.status, "unresolved")
                self.assertEqual(result.review_state, "requires_review")
                self.assertFalse(result.auto_activation_eligible)
                self.assertIsNone(result.parent_row_id)
                self.assertIsNone(result.academic_year)

    def test_unresolved_and_malformed_source_evidence_fail_closed_without_exceptions(self) -> None:
        for source_record in (
            {"ttl": "전혀 다른 일정", "etc1Cn": "2026-04-01", "etc3Cn": "2026-04-02"},
            {"ttl": "1학기 수강신청", "etc1Cn": "not-a-date", "etc3Cn": "2026-02-25"},
        ):
            result = self._match(sourceRecord=source_record)
            self.assertEqual(result.status, "unresolved")
            self.assertEqual(result.review_state, "requires_review")
            self.assertFalse(result.auto_activation_eligible)
            self.assertIsNone(result.parent_row_id)
            self.assertIsNone(result.parent_document_id)
            self.assertIsNone(result.academic_year)

    def test_ambiguous_and_semantic_conflict_are_distinct_and_ineligible(self) -> None:
        ambiguous_schedule = copy.deepcopy(self.schedule)
        duplicate = copy.deepcopy(ambiguous_schedule["rows"][0])
        duplicate["sourceOrdinal"] = 99
        duplicate["parentRowId"] = parent_row_id(ambiguous_schedule["parentDocument"]["parentDocumentId"], duplicate)
        material = {key: duplicate[key] for key in duplicate if key not in {"parentRowId", "rowFingerprintSha256"}}
        duplicate["rowFingerprintSha256"] = canonical_sha256(material)
        ambiguous_schedule["rows"].append(duplicate)
        ambiguous = match_academic_capture_item(capture_item=self._item(), parent_schedule=ambiguous_schedule, term_bundle_policy=self.policy)
        self.assertEqual(ambiguous.status, "ambiguous")
        self.assertFalse(ambiguous.auto_activation_eligible)

        semantic_schedule = copy.deepcopy(ambiguous_schedule)
        semantic_schedule["rows"][-1]["semanticEventCode"] = "fall_registration"
        semantic_schedule["rows"][-1]["academicPhase"] = "fall"
        semantic_schedule["rows"][-1]["termEvidence"] = ["2학기"]
        semantic_schedule["rows"][-1]["parentRowId"] = parent_row_id(semantic_schedule["parentDocument"]["parentDocumentId"], semantic_schedule["rows"][-1])
        material = {key: semantic_schedule["rows"][-1][key] for key in semantic_schedule["rows"][-1] if key not in {"parentRowId", "rowFingerprintSha256"}}
        semantic_schedule["rows"][-1]["rowFingerprintSha256"] = canonical_sha256(material)
        semantic = match_academic_capture_item(capture_item=self._item(), parent_schedule=semantic_schedule, term_bundle_policy=self.policy)
        self.assertEqual(semantic.status, "semantic_conflict")
        self.assertFalse(semantic.auto_activation_eligible)

    def test_changed_range_with_duplicate_title_candidates_is_ambiguous(self) -> None:
        duplicate_title_schedule = copy.deepcopy(self.schedule)
        duplicate = copy.deepcopy(duplicate_title_schedule["rows"][0])
        duplicate["sourceOrdinal"] = 99
        duplicate["normalizedStart"] = "2026-02-24"
        duplicate["normalizedEnd"] = "2026-02-26"
        duplicate["parentRowId"] = parent_row_id(
            duplicate_title_schedule["parentDocument"]["parentDocumentId"],
            duplicate,
        )
        material = {
            key: duplicate[key]
            for key in duplicate
            if key not in {"parentRowId", "rowFingerprintSha256"}
        }
        duplicate["rowFingerprintSha256"] = canonical_sha256(material)
        duplicate_title_schedule["rows"].append(duplicate)

        result = match_academic_capture_item(
            capture_item=self._item(sourceRecord={
                "ttl": "1학기 수강신청",
                "etc1Cn": "2026-02-22",
                "etc3Cn": "2026-02-27",
            }),
            parent_schedule=duplicate_title_schedule,
            term_bundle_policy=self.policy,
        )

        self.assertEqual(result.status, "ambiguous")
        self.assertEqual(result.review_state, "requires_review")
        self.assertFalse(result.auto_activation_eligible)
        self.assertIsNone(result.parent_row_id)
        self.assertIsNone(result.academic_year)

    def test_scope_conflict_and_insufficient_bundle_evidence_fail_closed(self) -> None:
        scope_conflict = self._match(academicScopeId="gangneung_wonju")
        self.assertEqual(scope_conflict.status, "scope_conflict")
        self.assertEqual(scope_conflict.academic_scope_id, "chuncheon_samcheok")
        self.assertFalse(scope_conflict.auto_activation_eligible)

        winter = self._match(sourceRecord={"ttl": "계절학기 개강", "etc1Cn": "2026-12-24", "etc3Cn": "2026-12-24"})
        self.assertEqual(winter.status, "insufficient_bundle_evidence")
        self.assertFalse(winter.auto_activation_eligible)

    def test_safe_url_mapping_has_detail_list_withheld_and_absent_states(self) -> None:
        detail = self._match()
        self.assertEqual((detail.publication_state, detail.representative_url), ("published_official_url", self._item()["sourceUrl"]))

        list_fallback = self._match(sourceUrl="https://www.kangwon.ac.kr/ko/bbs/714/list.do")
        self.assertEqual((list_fallback.publication_state, list_fallback.representative_url), ("published_safe_list_fallback", "https://www.kangwon.ac.kr/ko/bbs/714/list.do"))

        withheld = self._match(sourceUrl="https://evil.example/ko/bbs/714/detail.do?pstSn=991")
        self.assertEqual((withheld.publication_state, withheld.representative_url), ("withheld", None))
        self.assertIn("unsafe_source_url", withheld.warnings)
        self.assertEqual(withheld.review_state, "requires_review")
        self.assertFalse(withheld.auto_activation_eligible)

        absent = self._match(sourceUrl=None)
        self.assertEqual((absent.publication_state, absent.representative_url), ("absent", None))
        self.assertIn("source_url_absent", absent.warnings)
        self.assertFalse(absent.auto_activation_eligible)

    def test_normalization_is_conservative_and_parser_classification_is_ignored(self) -> None:
        self.assertEqual(normalize_academic_title(" １학기　수강신청 "), "1학기 수강신청")
        self.assertEqual(normalize_academic_title("1학기-수강신청"), "1학기 수강신청")
        self.assertNotEqual(normalize_academic_title("수강 신청"), normalize_academic_title("수강신청"))
        aliased = self._match(sourceRecord={
            "ttl": "1학기 수강 신청", "etc1Cn": "2026-02-23", "etc3Cn": "2026-02-25",
            "academicYear": 2099, "academicPhase": "fall", "semanticEventCode": "fall_registration",
        })
        self.assertEqual(aliased.status, "exact_match")
        self.assertEqual(aliased.academic_year, 2026)
        self.assertEqual(aliased.primary_term, "spring")

    def test_result_evidence_is_deep_frozen_and_does_not_mutate_source_inputs(self) -> None:
        schedule = copy.deepcopy(self.schedule)
        item = self._item()
        result = match_academic_capture_item(
            capture_item=item, parent_schedule=schedule, term_bundle_policy=self.policy,
        )
        with self.assertRaises(TypeError):
            result.evidence["parentRow"]["normalizedTitle"] = "tampered"
        with self.assertRaises(TypeError):
            result.evidence["captureItem"]["boardId"] = "873"
        item["sourceRecord"]["ttl"] = "tampered"  # type: ignore[index]
        schedule["rows"][0]["normalizedTitle"] = "tampered"
        self.assertEqual(result.evidence["parentRow"]["normalizedTitle"], "1학기 수강신청")
        self.assertEqual(result.evidence["captureItem"]["boardId"], "714")


if __name__ == "__main__":
    unittest.main()
