from __future__ import annotations

import os
import unittest

from academic_postgres_test_support import activation_payload, clear_academic_runtime, postgres_test_enabled
from persistence.academic_companion_store import AcademicActivationRequest
from persistence.postgres_academic_companion_store import PostgresAcademicCompanionStore


def as_request(payload: dict[str, object]) -> AcademicActivationRequest:
    return AcademicActivationRequest(
        calendar_event=payload["calendarEvent"],
        revision=payload["revision"],
        authority=payload["authority"],
        expected_active_revision_id=payload["expectedActiveRevisionId"],
        expected_head_generation=payload["expectedHeadGeneration"],
    )


@unittest.skipUnless(postgres_test_enabled(), "requires NOTICEPILOT_TEST_POSTGRES=true")
class PersistedAcademicEligibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.connection = psycopg.connect(os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"])

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        clear_academic_runtime(self.connection)
        self.store = PostgresAcademicCompanionStore()

    def _decision(self, *, event_nibble: str, revision_nibble: str, **kwargs: object) -> dict[str, object]:
        payload = activation_payload(
            event_nibble=event_nibble,
            revision_nibble=revision_nibble,
            **kwargs,
        )
        result = self.store.activate(as_request(payload))
        return dict(result.eligibility_decision)

    def test_persisted_eligibility_uses_existing_reason_precedence(self) -> None:
        cases = [
            ("1", "2", {}, True, "eligible_active_revision_confirmed"),
            ("3", "4", {"representative_source_publication_status": "absent"}, True, "eligible_active_revision_confirmed"),
            ("5", "6", {"review_state": "requires_review", "has_valid_normalized_date": False, "has_authoritative_operational_date": False, "representative_source_publication_status": "withheld"}, False, "review_state_requires_review"),
            ("7", "8", {"review_state": "unknown"}, False, "review_state_unknown"),
            ("9", "a", {"has_valid_normalized_date": False, "has_authoritative_operational_date": False, "representative_source_publication_status": "withheld"}, False, "invalid_normalized_date"),
            ("b", "c", {"has_authoritative_operational_date": False, "representative_source_publication_status": "withheld"}, False, "missing_authoritative_operational_date"),
            ("d", "e", {"representative_source_publication_status": "withheld"}, False, "representative_source_withheld"),
        ]
        for event_nibble, revision_nibble, kwargs, eligible, reason in cases:
            with self.subTest(reason=reason):
                decision = self._decision(
                    event_nibble=event_nibble,
                    revision_nibble=revision_nibble,
                    **kwargs,
                )
                self.assertEqual(decision["eligible"], eligible)
                self.assertEqual(decision["reason"], reason)
