from __future__ import annotations

import copy
import unittest
from dataclasses import replace
from pathlib import Path

from noticepilot_academic_parent_matching import match_academic_capture_item
from noticepilot_academic_parent_schedule import load_academic_parent_schedule
from noticepilot_academic_term_bundle_policy import load_academic_term_bundle_policy
from persistence.academic_parent_authority_store import (
    AcademicAuthorityBindingRequest,
    AcademicParentAuthorityValidationError,
    PersistedAcademicLiveSourceCaptureItem,
    validate_academic_authority_binding_capture_item,
    normalize_academic_authority_binding,
    normalize_academic_parent_authority,
)


ROOT = Path(__file__).resolve().parents[1]
PARENT_SCHEDULE = ROOT / "configs" / "academic_parent_schedules" / "knu_2026_academic_calendar.v0.1.json"
TERM_POLICY = ROOT / "configs" / "academic_term_bundle_policy.v0.1.json"


class AcademicParentAuthorityStoreContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schedule = load_academic_parent_schedule(PARENT_SCHEDULE)
        cls.term_policy = load_academic_term_bundle_policy(TERM_POLICY)

    def _resolution(self, **item_overrides: object):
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
        item.update(item_overrides)
        return match_academic_capture_item(
            capture_item=item,
            parent_schedule=self.schedule,
            term_bundle_policy=self.term_policy,
        )

    def _request(self, **item_overrides: object) -> AcademicAuthorityBindingRequest:
        return AcademicAuthorityBindingRequest(
            resolution=self._resolution(**item_overrides),
            matching_policy_version="noticepilot.academicParentMatching.v0.1",
            term_policy_version="noticepilot.academicTermBundlePolicy.v0.1",
        )

    def _persisted_item(self) -> PersistedAcademicLiveSourceCaptureItem:
        return PersistedAcademicLiveSourceCaptureItem(
            capture_item_id="accliveitem_0123456789abcdef0123456789abcdef",
            capture_row_id="acclivecap_0123456789abcdef0123456789abcdef",
            institution_id="kangwon.ac.kr",
            board_id="714",
            academic_scope_id="chuncheon_samcheok",
            pst_sn="991",
            source_url="https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991",
            source_ordinal=0,
            source_record={
                "pstSn": "991",
                "ttl": "1학기 수강신청",
                "etc1Cn": "2026-02-23",
                "etc3Cn": "2026-02-25",
            },
            record_fingerprint="0" * 64,
        )

    def test_parent_fixture_normalizes_to_exact_document_and_row_fingerprints(self) -> None:
        normalized = normalize_academic_parent_authority(self.schedule)
        self.assertEqual(normalized.parent_document_id, "knu-academic-calendar-2026")
        self.assertEqual(normalized.academic_year, 2026)
        self.assertEqual(
            normalized.document_sha256,
            "fda08ec20952def1617595f83aefa5c75cf34877a118939a4daf99d89625953e",
        )
        self.assertEqual(len(normalized.rows), 12)
        self.assertEqual(
            normalized.rows[10]["rowFingerprintSha256"],
            "cf14285ceea9261521bc0c042f5348255a99b0745644d748df2f22ea06f682b2",
        )

    def test_exact_binding_uses_natural_identity_and_fingerprints_operational_values(self) -> None:
        first = normalize_academic_authority_binding(self._request())
        second = normalize_academic_authority_binding(self._request())
        extended = normalize_academic_authority_binding(
            self._request(sourceRecord={
                "ttl": "1학기 수강신청",
                "etc1Cn": "2026-02-23",
                "etc3Cn": "2026-02-26",
            })
        )
        self.assertRegex(first.binding_id, r"^acadauthbind_[0-9a-f]{32}$")
        self.assertEqual(first.binding_id, second.binding_id)
        self.assertEqual(first.binding_id, extended.binding_id)
        self.assertEqual(first.academic_year, 2026)
        self.assertEqual(first.term_memberships, ("spring",))
        self.assertEqual(first.operational_end, "2026-02-25")
        self.assertNotEqual(first.binding_fingerprint_sha256, extended.binding_fingerprint_sha256)

    def test_live_correction_binding_remains_review_only(self) -> None:
        normalized = normalize_academic_authority_binding(
            self._request(sourceRecord={
                "ttl": "수강신청 접수 안내",
                "etc1Cn": "2026-02-23",
                "etc3Cn": "2026-02-25",
            })
        )
        self.assertEqual(normalized.resolution_status, "live_correction_match")
        self.assertEqual(normalized.resolution_review_state, "requires_review")
        self.assertFalse(normalized.auto_activation_eligible)
        self.assertEqual(normalized.parent_row_id, self.schedule["rows"][0]["parentRowId"])

    def test_rejects_year_spoof_and_nonpublishable_auto_activation(self) -> None:
        resolution = self._resolution()
        with self.assertRaises(AcademicParentAuthorityValidationError):
            normalize_academic_authority_binding(AcademicAuthorityBindingRequest(
                resolution=replace(resolution, academic_year=2027),
                matching_policy_version="noticepilot.academicParentMatching.v0.1",
                term_policy_version="noticepilot.academicTermBundlePolicy.v0.1",
            ))
        withheld = replace(
            resolution,
            publication_state="withheld",
            representative_url=None,
            review_state="requires_review",
            auto_activation_eligible=False,
        )
        normalized = normalize_academic_authority_binding(AcademicAuthorityBindingRequest(
            resolution=withheld,
            matching_policy_version="noticepilot.academicParentMatching.v0.1",
            term_policy_version="noticepilot.academicTermBundlePolicy.v0.1",
        ))
        self.assertEqual(normalized.source_publication_status, "withheld")
        self.assertFalse(normalized.auto_activation_eligible)

    def test_parent_fixture_mutation_must_remain_q1_valid(self) -> None:
        changed = copy.deepcopy(self.schedule)
        changed["parentDocument"]["academicYear"] = 2027
        with self.assertRaises(AcademicParentAuthorityValidationError):
            normalize_academic_parent_authority(changed)

    def test_binding_must_match_persisted_source_url_and_native_schedule(self) -> None:
        binding = normalize_academic_authority_binding(self._request())
        validate_academic_authority_binding_capture_item(binding, self._persisted_item())
        for changed in (
            replace(binding, operational_end="2026-02-26"),
            replace(
                binding,
                source_publication_status="published_safe_list_fallback",
                representative_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do",
            ),
        ):
            with self.subTest(changed=changed):
                with self.assertRaises(AcademicParentAuthorityValidationError):
                    validate_academic_authority_binding_capture_item(
                        changed, self._persisted_item(),
                    )

    def test_all_rowless_q2_outcomes_are_review_only_bindings(self) -> None:
        unresolved = self._resolution(sourceRecord={
            "ttl": None,
            "etc1Cn": None,
            "etc3Cn": None,
        })
        for status in (
            "unresolved",
            "ambiguous",
            "scope_conflict",
            "semantic_conflict",
            "insufficient_bundle_evidence",
        ):
            with self.subTest(status=status):
                normalized = normalize_academic_authority_binding(
                    AcademicAuthorityBindingRequest(
                        resolution=replace(unresolved, status=status),
                        matching_policy_version="noticepilot.academicParentMatching.v0.1",
                        term_policy_version="noticepilot.academicTermBundlePolicy.v0.1",
                        parent_document_id="knu-academic-calendar-2026",
                    )
                )
                self.assertEqual(normalized.resolution_status, status)
                self.assertIsNone(normalized.parent_row_id)
                self.assertIsNone(normalized.academic_year)
                self.assertIsNone(normalized.primary_term)
                self.assertEqual(normalized.term_memberships, ())
                self.assertIsNone(normalized.operational_title)
                self.assertEqual(normalized.resolution_review_state, "requires_review")
                self.assertFalse(normalized.auto_activation_eligible)
