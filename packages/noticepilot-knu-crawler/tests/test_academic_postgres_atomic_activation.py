from __future__ import annotations

import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from academic_postgres_test_support import activation_payload, clear_academic_runtime, postgres_test_enabled
from persistence.academic_companion_store import (
    AcademicActivationRequest,
    AcademicAmbiguousCommitError,
    AcademicConflictError,
    AcademicNotFoundError,
)
from persistence.postgres_academic_companion_store import (
    AcademicInjectedFailure,
    PostgresAcademicCompanionStore,
)


def as_request(payload: dict[str, object]) -> AcademicActivationRequest:
    return AcademicActivationRequest(
        calendar_event=payload["calendarEvent"],
        revision=payload["revision"],
        authority=payload["authority"],
        expected_active_revision_id=payload["expectedActiveRevisionId"],
        expected_head_generation=payload["expectedHeadGeneration"],
    )


@unittest.skipUnless(postgres_test_enabled(), "requires NOTICEPILOT_TEST_POSTGRES=true")
class AcademicPostgresAtomicActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.connection = psycopg.connect(os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"])

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        clear_academic_runtime(self.connection)

    def _activation_count(self) -> tuple[int, int]:
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT "
                "(SELECT count(*) FROM noticepilot.academic_calendar_event_activation), "
                "(SELECT count(*) FROM noticepilot.academic_calendar_event_head)"
            )
            row = cursor.fetchone()
        return int(row[0]), int(row[1])

    def test_failure_before_commit_rolls_back_history_and_head(self) -> None:
        for point, event_nibble, revision_nibble in (
            ("after_activation_insert", "2", "3"),
            ("after_head_write", "4", "5"),
            ("before_commit", "6", "7"),
        ):
            with self.subTest(point=point):
                payload = activation_payload(
                    event_nibble=event_nibble,
                    revision_nibble=revision_nibble,
                )
                store = PostgresAcademicCompanionStore(failure_point=point)
                with self.assertRaises(AcademicInjectedFailure):
                    store.activate(as_request(payload))
                self.assertEqual(self._activation_count(), (0, 0))
                with self.assertRaises(AcademicNotFoundError):
                    PostgresAcademicCompanionStore().load_active_context(
                        payload["calendarEvent"]["calendarEventId"]
                    )

    def test_after_commit_failure_is_ambiguous_and_identical_retry_is_safe(self) -> None:
        payload = activation_payload(event_nibble="8", revision_nibble="9")
        with self.assertRaises(AcademicAmbiguousCommitError):
            PostgresAcademicCompanionStore(failure_point="after_commit").activate(as_request(payload))
        self.assertEqual(self._activation_count(), (1, 1))
        retry = PostgresAcademicCompanionStore().activate(as_request(payload))
        self.assertEqual(retry.status, "already_active")
        self.assertEqual(retry.head_generation, 1)
        self.assertEqual(self._activation_count(), (1, 1))

    def test_first_write_real_postgres_race_serializes_with_advisory_lock(self) -> None:
        first = activation_payload(event_nibble="a", revision_nibble="b")
        second = activation_payload(event_nibble="a", revision_nibble="c")
        barrier = threading.Barrier(2)

        def writer(payload: dict[str, object]):
            barrier.wait(timeout=10)
            try:
                return ("success", PostgresAcademicCompanionStore().activate(as_request(payload)))
            except AcademicConflictError:
                return ("conflict", None)

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(writer, (first, second)))
        self.assertEqual(sorted(kind for kind, _ in outcomes), ["conflict", "success"])
        self.assertEqual(self._activation_count(), (1, 1))
        successful = next(result for kind, result in outcomes if kind == "success")
        self.assertEqual(successful.head_generation, 1)

    def test_existing_head_real_postgres_race_has_one_winner_and_one_conflict(self) -> None:
        initial = activation_payload(event_nibble="d", revision_nibble="e")
        PostgresAcademicCompanionStore().activate(as_request(initial))
        candidate_a = activation_payload(
            event_nibble="d",
            revision_nibble="f",
            previous_revision_id=initial["revision"]["revisionId"],
            revision_number=2,
            head_generation=1,
        )
        candidate_b = activation_payload(
            event_nibble="d",
            revision_nibble="0",
            previous_revision_id=initial["revision"]["revisionId"],
            revision_number=2,
            head_generation=1,
        )
        barrier = threading.Barrier(2)

        def writer(payload: dict[str, object]):
            barrier.wait(timeout=10)
            try:
                return ("success", PostgresAcademicCompanionStore().activate(as_request(payload)))
            except AcademicConflictError:
                return ("conflict", None)

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(writer, (candidate_a, candidate_b)))
        self.assertEqual(sorted(kind for kind, _ in outcomes), ["conflict", "success"])
        self.assertEqual(self._activation_count(), (2, 1))
        successful = next(result for kind, result in outcomes if kind == "success")
        self.assertEqual(successful.head_generation, 2)
