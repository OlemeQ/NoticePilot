from __future__ import annotations

import os
import unittest
from copy import deepcopy

from academic_postgres_test_support import activation_payload, clear_academic_runtime, postgres_test_enabled
from persistence.academic_companion_store import (
    AcademicActivationRequest,
    AcademicConflictError,
    AcademicIntegrityError,
    AcademicStoreValidationError,
)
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
class PostgresAcademicCompanionStoreTests(unittest.TestCase):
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

    def test_new_event_then_second_revision_uses_generation_and_cas(self) -> None:
        first = activation_payload(event_nibble="1", revision_nibble="2")
        created = self.store.activate(as_request(first))
        self.assertEqual(created.status, "created")
        self.assertEqual(created.head_generation, 1)

        second = activation_payload(
            event_nibble="1",
            revision_nibble="3",
            previous_revision_id=first["revision"]["revisionId"],
            revision_number=2,
            head_generation=1,
        )
        activated = self.store.activate(as_request(second))
        self.assertEqual(activated.status, "activated")
        self.assertEqual(activated.head_generation, 2)
        self.assertEqual(activated.active_revision_id, second["revision"]["revisionId"])
        history = self.store.list_revision_history(first["calendarEvent"]["calendarEventId"])
        self.assertEqual([row["headGeneration"] for row in history], [1, 2])

    def test_identical_retry_is_already_active_without_generation_increment(self) -> None:
        payload = activation_payload(event_nibble="4", revision_nibble="5")
        self.assertEqual(self.store.activate(as_request(payload)).status, "created")
        retry = self.store.activate(as_request(deepcopy(payload)))
        self.assertEqual(retry.status, "already_active")
        self.assertEqual(retry.head_generation, 1)
        self.assertEqual(
            len(self.store.list_revision_history(payload["calendarEvent"]["calendarEventId"])),
            1,
        )

    def test_revision_identity_collision_is_rejected(self) -> None:
        payload = activation_payload(event_nibble="6", revision_nibble="7")
        self.store.activate(as_request(payload))
        collision = deepcopy(payload)
        collision["authority"]["reviewState"] = "requires_review"
        with self.assertRaisesRegex(AcademicConflictError, "revision_identity_collision"):
            self.store.activate(as_request(collision))

    def test_stale_expected_head_is_rejected(self) -> None:
        first = activation_payload(event_nibble="8", revision_nibble="9")
        self.store.activate(as_request(first))
        stale = activation_payload(
            event_nibble="8",
            revision_nibble="a",
            previous_revision_id=first["revision"]["revisionId"],
            revision_number=2,
            head_generation=99,
        )
        with self.assertRaisesRegex(AcademicConflictError, "stale_head"):
            self.store.activate(as_request(stale))

    def test_invalid_relationships_and_companion_are_rejected_before_transaction(self) -> None:
        payload = activation_payload(event_nibble="b", revision_nibble="c")
        invalid_authority = deepcopy(payload)
        invalid_authority["authority"]["representativeSourceLinkId"] = None
        with self.assertRaises(AcademicStoreValidationError):
            self.store.activate(as_request(invalid_authority))

        mismatch = deepcopy(payload)
        mismatch["authority"]["calendarEventId"] = "evt_ffffffffffffffffffffffffffffffff"
        with self.assertRaises(AcademicStoreValidationError):
            self.store.activate(as_request(mismatch))

    def test_database_trigger_digests_bind_jsonb_payloads(self) -> None:
        payload = activation_payload(event_nibble="d", revision_nibble="e")
        self.store.activate(as_request(payload))
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT event_digest,
                       encode(sha256(convert_to(event_payload::text, 'UTF8')), 'hex'),
                       revision_digest,
                       encode(sha256(convert_to(revision_payload::text, 'UTF8')), 'hex'),
                       authority_digest,
                       encode(sha256(convert_to(authority_payload::text, 'UTF8')), 'hex')
                FROM noticepilot.academic_calendar_event_activation
                """
            )
            row = cursor.fetchone()
        self.assertEqual(row[0], row[1])
        self.assertEqual(row[2], row[3])
        self.assertEqual(row[4], row[5])

    def test_forged_low_level_digest_values_are_overwritten_by_database_trigger(self) -> None:
        from psycopg.types.json import Jsonb

        payload = activation_payload(event_nibble="2", revision_nibble="4")
        event = payload["calendarEvent"]
        revision = payload["revision"]
        authority = payload["authority"]
        with self.connection.transaction():
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO noticepilot.academic_calendar_event_activation (
                      revision_id, calendar_event_id, previous_revision_id,
                      head_generation, event_payload, revision_payload,
                      authority_payload, event_digest, revision_digest,
                      authority_digest, recorded_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        revision["revisionId"],
                        event["calendarEventId"],
                        None,
                        1,
                        Jsonb(event),
                        Jsonb(revision),
                        Jsonb(authority),
                        "0" * 64,
                        "1" * 64,
                        "2" * 64,
                        revision["recordedAt"],
                    ),
                )
                cursor.execute(
                    """
                    SELECT event_digest,
                           encode(sha256(convert_to(event_payload::text, 'UTF8')), 'hex'),
                           revision_digest,
                           encode(sha256(convert_to(revision_payload::text, 'UTF8')), 'hex'),
                           authority_digest,
                           encode(sha256(convert_to(authority_payload::text, 'UTF8')), 'hex')
                    FROM noticepilot.academic_calendar_event_activation
                    WHERE revision_id = %s
                    """,
                    (revision["revisionId"],),
                )
                row = cursor.fetchone()
        self.assertNotEqual(row[0], "0" * 64)
        self.assertNotEqual(row[2], "1" * 64)
        self.assertNotEqual(row[4], "2" * 64)
        self.assertEqual(row[0], row[1])
        self.assertEqual(row[2], row[3])
        self.assertEqual(row[4], row[5])

    def test_history_update_and_delete_are_rejected_but_head_cas_update_is_allowed(self) -> None:
        payload = activation_payload(event_nibble="f", revision_nibble="0")
        self.store.activate(as_request(payload))
        revision_id = payload["revision"]["revisionId"]
        event_id = payload["calendarEvent"]["calendarEventId"]
        with self.assertRaises(Exception):
            with self.connection.transaction():
                with self.connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE noticepilot.academic_calendar_event_activation "
                        "SET recorded_at = recorded_at WHERE revision_id = %s",
                        (revision_id,),
                    )
        with self.assertRaises(Exception):
            with self.connection.transaction():
                with self.connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM noticepilot.academic_calendar_event_activation WHERE revision_id = %s",
                        (revision_id,),
                    )
        with self.connection.transaction():
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE noticepilot.academic_calendar_event_head
                    SET updated_at = clock_timestamp()
                    WHERE calendar_event_id = %s
                      AND active_revision_id = %s
                      AND head_generation = 1
                    """,
                    (event_id, revision_id),
                )
                self.assertEqual(cursor.rowcount, 1)

    def test_reader_rejects_corrupted_head_generation(self) -> None:
        payload = activation_payload(event_nibble="1", revision_nibble="f")
        self.store.activate(as_request(payload))
        with self.connection.transaction():
            with self.connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE noticepilot.academic_calendar_event_head "
                    "SET head_generation = 77 WHERE calendar_event_id = %s",
                    (payload["calendarEvent"]["calendarEventId"],),
                )
        with self.assertRaises(AcademicIntegrityError):
            self.store.load_active_context(payload["calendarEvent"]["calendarEventId"])
