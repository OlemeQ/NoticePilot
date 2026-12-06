from __future__ import annotations

import unittest

from noticepilot_academic_authority_activation_adapter import (
    AcademicAuthorityActivationAdapter,
    AcademicAuthorityActivationRejectedError,
)
from persistence.academic_authority_activation_store import (
    AcademicAuthorityActivationCandidate,
    AcademicAuthorityActivationReceipt,
    AcademicAuthorityEventIdentity,
    AcademicAuthorityHistoricalActivation,
    AcademicAuthoritySourceLink,
)
from noticepilot_postgres_persistence import canonical_sha256


def candidate(**changes: object) -> AcademicAuthorityActivationCandidate:
    values: dict[str, object] = {
        "binding_id": "acadauthbind_" + "1" * 32,
        "binding_fingerprint_sha256": "2" * 64,
        "capture_item_id": "accliveitem_" + "3" * 32,
        "parent_document_id": "knu-academic-calendar-2026",
        "parent_row_id": "acadparentrow_" + "4" * 32,
        "institution_id": "kangwon.ac.kr",
        "academic_year": 2026,
        "academic_scope_id": "chuncheon_samcheok",
        "primary_term": "spring",
        "subscription_bundle": "spring_summer",
        "operational_title": "1학기 수강신청",
        "operational_start": "2026-02-23",
        "operational_end": "2026-02-25",
        "resolution_status": "exact_match",
        "resolution_review_state": "auto_confirmed",
        "auto_activation_eligible": True,
        "source_publication_status": "published_official_url",
        "representative_url": "https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991",
        "board_id": "714",
        "pst_sn": "991",
        "observed_source_url": "https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991",
        "document_sha256": "fda08ec20952def1617595f83aefa5c75cf34877a118939a4daf99d89625953e",
        "evidence": {"binding": "persisted"},
    }
    values.update(changes)
    return AcademicAuthorityActivationCandidate(**values)


class FakeAuthorityStore:
    def __init__(self, value: AcademicAuthorityActivationCandidate) -> None:
        self.value = value
        self.receipt = None
        self.prepared = False

    def load_candidate(self, binding_id: str):
        self.requested = binding_id
        return self.value

    def prepare_activation(self, value):
        self.prepared = True
        return (
            AcademicAuthorityEventIdentity(
                event_identity_key="5" * 64,
                calendar_event_id="evt_" + "6" * 32,
            ),
            AcademicAuthoritySourceLink(
                source_link_id="evsrc_" + "7" * 32,
                source_identity_key="kangwon.ac.kr:714:991",
            ),
        )

    def read_receipt(self, binding_id: str):
        return self.receipt

    def find_binding_activation(self, candidate, identity, source_link, projection):
        return getattr(self, "historical", None)

    def persist_receipt(self, request):
        self.persisted_receipt = request
        return request


class FakeCompanionStore:
    def __init__(self, context=None) -> None:
        self.context = context
        self.requests = []

    def load_active_context(self, event_id: str):
        if self.context is None:
            from persistence.academic_companion_store import AcademicNotFoundError
            raise AcademicNotFoundError("missing")
        return self.context

    def activate(self, request):
        self.requests.append(request)
        return type("Result", (), {
            "status": "created",
            "calendar_event_id": request.calendar_event["calendarEventId"],
            "active_revision_id": request.revision["revisionId"],
            "head_generation": 1,
        })()


class AcademicAuthorityActivationAdapterTests(unittest.TestCase):
    def test_public_boundary_accepts_binding_id_and_builds_strict_created_projection(self) -> None:
        authority = FakeAuthorityStore(candidate())
        companion = FakeCompanionStore()
        result = AcademicAuthorityActivationAdapter(
            authority_store=authority,
            companion_store=companion,
            now=lambda: "2026-07-29T00:00:00Z",
            opaque=lambda prefix: f"{prefix}_" + "8" * 32,
        ).activate("acadauthbind_" + "1" * 32)

        self.assertTrue(authority.prepared)
        self.assertEqual(result.status, "created")
        request = companion.requests[0]
        self.assertEqual(request.calendar_event["registryId"], "academic-authority-qrs-v0.1")
        self.assertEqual(request.calendar_event["canonicalCandidateId"], "acadauthbind_" + "1" * 32)
        self.assertEqual(request.calendar_event["canonicalSourceNoticeId"], "knu-714-991")
        self.assertEqual(request.calendar_event["projection"], {
            "title": "1학기 수강신청",
            "startDate": "2026-02-23",
            "endDate": "2026-02-25",
            "academicYear": 2026,
            "academicScopeId": "chuncheon_samcheok",
            "primaryTerm": "spring",
            "subscriptionBundle": "spring_summer",
        })
        self.assertEqual(request.revision["kind"], "created")
        self.assertEqual(request.authority["representativeSourceLinkId"], "evsrc_" + "7" * 32)

    def test_rejects_review_only_or_unapproved_binding_before_source_link(self) -> None:
        for change in (
            {"resolution_status": "live_correction_match"},
            {"resolution_review_state": "requires_review"},
            {"auto_activation_eligible": False},
            {"document_sha256": "0" * 64},
            {"source_publication_status": "absent", "representative_url": None},
        ):
            with self.subTest(change=change):
                authority = FakeAuthorityStore(candidate(**change))
                with self.assertRaises(AcademicAuthorityActivationRejectedError):
                    AcademicAuthorityActivationAdapter(
                        authority_store=authority,
                        companion_store=FakeCompanionStore(),
                    ).activate("acadauthbind_" + "1" * 32)
                self.assertFalse(authority.prepared)

    def test_same_projection_reuses_active_revision_without_new_revision(self) -> None:
        value = candidate(binding_id="acadauthbind_" + "9" * 32)
        projection = {
            "title": value.operational_title,
            "startDate": value.operational_start,
            "endDate": value.operational_end,
            "academicYear": 2026,
            "academicScopeId": value.academic_scope_id,
            "primaryTerm": value.primary_term,
            "subscriptionBundle": value.subscription_bundle,
        }
        context = {
            "calendarEvent": {
                "calendarEventId": "evt_" + "6" * 32,
                "activeRevisionId": "evrev_" + "a" * 32,
                "projection": projection,
                "revisionNumber": 1,
                "sequence": 0,
                "createdAt": "2026-07-28T00:00:00Z",
            },
            "headGeneration": 1,
        }
        authority = FakeAuthorityStore(value)
        companion = FakeCompanionStore(context)
        result = AcademicAuthorityActivationAdapter(
            authority_store=authority,
            companion_store=companion,
        ).activate(value.binding_id)
        self.assertEqual(result.status, "reused")
        self.assertEqual(companion.requests, [])
        self.assertEqual(authority.persisted_receipt.active_revision_id, "evrev_" + "a" * 32)

    def test_changed_strict_extension_uses_head_cas_and_sequence_increment(self) -> None:
        value = candidate(
            binding_id="acadauthbind_" + "b" * 32,
            resolution_status="strict_extension_match",
            operational_end="2026-02-26",
        )
        context = {
            "calendarEvent": {
                "calendarEventId": "evt_" + "6" * 32,
                "activeRevisionId": "evrev_" + "a" * 32,
                "projection": {
                    "title": "1학기 수강신청",
                    "startDate": "2026-02-23",
                    "endDate": "2026-02-25",
                    "academicYear": 2026,
                    "academicScopeId": "chuncheon_samcheok",
                    "primaryTerm": "spring",
                    "subscriptionBundle": "spring_summer",
                },
                "revisionNumber": 1,
                "sequence": 0,
                "createdAt": "2026-07-28T00:00:00Z",
            },
            "headGeneration": 1,
        }
        authority = FakeAuthorityStore(value)
        companion = FakeCompanionStore(context)
        AcademicAuthorityActivationAdapter(
            authority_store=authority,
            companion_store=companion,
            now=lambda: "2026-07-29T00:00:00Z",
            opaque=lambda prefix: f"{prefix}_" + "c" * 32,
        ).activate(value.binding_id)
        request = companion.requests[0]
        self.assertEqual(request.expected_active_revision_id, "evrev_" + "a" * 32)
        self.assertEqual(request.expected_head_generation, 1)
        self.assertEqual(request.revision["kind"], "extension")
        self.assertEqual(request.revision["revisionNumber"], 2)
        self.assertEqual(request.revision["sequence"], 1)

    def test_historical_binding_activation_completes_receipt_without_reverting_head(self) -> None:
        value = candidate(
            binding_id="acadauthbind_" + "d" * 32,
            resolution_status="strict_extension_match",
            operational_end="2026-02-26",
        )
        authority = FakeAuthorityStore(value)
        authority.historical = AcademicAuthorityHistoricalActivation(
            active_revision_id="evrev_" + "e" * 32,
            head_generation=2,
            activation_status="activated",
        )
        advanced = {
            "calendarEvent": {
                "calendarEventId": "evt_" + "6" * 32,
                "activeRevisionId": "evrev_" + "f" * 32,
                "projection": {"title": "newer projection"},
                "revisionNumber": 3,
                "sequence": 2,
                "createdAt": "2026-07-28T00:00:00Z",
            },
            "headGeneration": 3,
        }
        companion = FakeCompanionStore(advanced)
        result = AcademicAuthorityActivationAdapter(
            authority_store=authority,
            companion_store=companion,
        ).activate(value.binding_id)
        self.assertEqual(result.status, "reused")
        self.assertEqual(result.active_revision_id, "evrev_" + "e" * 32)
        self.assertEqual(result.head_generation, 2)
        self.assertEqual(companion.requests, [])

    def test_existing_reused_receipt_must_match_current_binding_projection(self) -> None:
        value = candidate(binding_id="acadauthbind_" + "d" * 32)
        authority = FakeAuthorityStore(value)
        authority.receipt = AcademicAuthorityActivationReceipt(
            receipt_id="acadactrcpt_" + "0" * 32,
            binding_id=value.binding_id,
            event_identity_key="5" * 64,
            calendar_event_id="evt_" + "6" * 32,
            source_link_id="evsrc_" + "7" * 32,
            active_revision_id="evrev_" + "e" * 32,
            head_generation=1,
            activation_status="reused",
            projection_fingerprint_sha256=canonical_sha256({
                "title": "다른 유효 일정",
                "startDate": "2026-02-23",
                "endDate": "2026-02-25",
                "academicYear": 2026,
                "academicScopeId": "chuncheon_samcheok",
                "primaryTerm": "spring",
                "subscriptionBundle": "spring_summer",
            }),
        )

        with self.assertRaises(AcademicAuthorityActivationRejectedError):
            AcademicAuthorityActivationAdapter(
                authority_store=authority,
                companion_store=FakeCompanionStore(),
            ).activate(value.binding_id)


if __name__ == "__main__":
    unittest.main()
