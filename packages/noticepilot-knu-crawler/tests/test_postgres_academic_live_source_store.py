from __future__ import annotations

import os
import threading
import unittest
from dataclasses import replace

from academic_postgres_test_support import (
    ROOT,
    clear_academic_qrs_test_state,
    postgres_test_enabled,
    require_safe_test_database,
)
from noticepilot_postgres_persistence import execute_migrations
from persistence.academic_live_source_store import (
    AcademicLiveSourceAmbiguousCommitError,
    AcademicLiveSourceCaptureItem,
    AcademicLiveSourceCaptureRequest,
    AcademicLiveSourceConflictError,
    AcademicLiveSourceValidationError,
    validate_academic_live_source_capture_request,
)
from persistence.postgres_academic_live_source_store import (
    AcademicLiveSourceInjectedFailure,
    PostgresAcademicLiveSourceStore,
)


def capture_request(*, capture_id: str = "capture-714-20260728", title: str = "일정") -> AcademicLiveSourceCaptureRequest:
    return AcademicLiveSourceCaptureRequest(
        capture_id=capture_id, institution_id="kangwon.ac.kr", board_id="714",
        academic_scope_id="chuncheon_samcheok",
        requested_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
        effective_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
        fetched_at="2026-07-28T00:00:00Z", http_status=200, content_type="text/html",
        etag=None, last_modified=None, body_bytes=b"official 714 response bytes",
        parser_name="noticepilot_academic_schedule_source", parser_version="v0.1",
        source_items=tuple(
            AcademicLiveSourceCaptureItem(
                pst_sn=str(7000 + ordinal),
                source_url=f"https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn={7000 + ordinal}",
                source_ordinal=ordinal,
                source_record={"pstSn": str(7000 + ordinal), "ttl": f"{title} {ordinal}"},
            )
            for ordinal in range(10)
        ),
    )


@unittest.skipUnless(postgres_test_enabled(), "requires NOTICEPILOT_TEST_POSTGRES=true")
class PostgresAcademicLiveSourceStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.database_url = os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
        cls.connection = psycopg.connect(cls.database_url)
        require_safe_test_database(cls.connection)
        execute_migrations(cls.connection, ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        clear_academic_qrs_test_state(self.connection)

    def _counts(self) -> tuple[int, ...]:
        tables = (
            "academic_calendar_event_activation", "academic_calendar_event_head", "academic_source_event_binding",
            "calendar_event", "calendar_event_revision", "feed_snapshot", "subscription_feed",
            "academic_direct_feed_registration",
        )
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT " + ", ".join(f"(SELECT count(*) FROM noticepilot.{table})" for table in tables))
            return tuple(int(value) for value in cursor.fetchone())

    def test_actual_714_shape_with_ten_items_is_unresolved_and_idempotent(self) -> None:
        before = self._counts()
        request = capture_request()
        first = PostgresAcademicLiveSourceStore(database_url=self.database_url).persist(request)
        second = PostgresAcademicLiveSourceStore(database_url=self.database_url).persist(request)
        self.assertEqual(first.status, "committed")
        self.assertEqual(second.status, "already_applied")
        self.assertEqual(first.item_count, 10)
        self.assertEqual(before, self._counts())

    def test_failure_points_roll_back_and_after_commit_replays(self) -> None:
        request = capture_request()
        for point in ("after_capture_insert", "after_first_item_insert", "after_all_items_insert", "before_commit"):
            with self.subTest(point=point):
                with self.assertRaises(AcademicLiveSourceInjectedFailure):
                    PostgresAcademicLiveSourceStore(database_url=self.database_url, failure_point=point).persist(request)
                with self.connection.cursor() as cursor:
                    cursor.execute("SELECT count(*) FROM noticepilot.academic_live_source_capture")
                    self.assertEqual(cursor.fetchone()[0], 0)
        with self.assertRaises(AcademicLiveSourceAmbiguousCommitError):
            PostgresAcademicLiveSourceStore(database_url=self.database_url, failure_point="after_commit").persist(request)
        self.assertEqual(PostgresAcademicLiveSourceStore(database_url=self.database_url).persist(request).status, "already_applied")

    def test_capture_conflict_same_body_new_capture_and_database_immutability(self) -> None:
        request = capture_request()
        store = PostgresAcademicLiveSourceStore(database_url=self.database_url)
        result = store.persist(request)
        changed = replace(
            request,
            source_items=(replace(
                request.source_items[0],
                source_record={"pstSn": "7000", "ttl": "changed"},
            ),) + request.source_items[1:],
        )
        with self.assertRaises(AcademicLiveSourceConflictError) as conflict:
            store.persist(changed)
        self.assertEqual(conflict.exception.reason, "capture_id_conflict")
        self.assertEqual(store.persist(replace(request, capture_id="capture-714-same-body-new-id")).status, "committed")
        with self.connection.cursor() as cursor:
            with self.assertRaises(Exception) as mutation:
                cursor.execute("UPDATE noticepilot.academic_live_source_capture SET parser_name = 'nope' WHERE capture_row_id = %s", (result.capture_row_id,))
        self.connection.rollback()
        self.assertEqual(getattr(mutation.exception, "sqlstate", None), "55000")

    def test_database_body_trigger_and_validation_reject_duplicate_item(self) -> None:
        request = capture_request()
        result = PostgresAcademicLiveSourceStore(database_url=self.database_url).persist(request)
        normalized = validate_academic_live_source_capture_request(request)
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT body_length, body_sha256, octet_length(body_bytes), encode(sha256(body_bytes), 'hex') FROM noticepilot.academic_live_source_capture WHERE capture_row_id = %s", (result.capture_row_id,))
            self.assertEqual(cursor.fetchone(), (normalized.body_length, normalized.body_sha256, normalized.body_length, normalized.body_sha256))
        duplicate = replace(request, source_items=(request.source_items[0], replace(request.source_items[0], source_ordinal=1)))
        with self.assertRaises(AcademicLiveSourceValidationError):
            validate_academic_live_source_capture_request(duplicate)

    def test_two_connection_concurrency_identical_and_conflicting_replays(self) -> None:
        request = capture_request()
        outcomes: list[object] = []
        barrier = threading.Barrier(2)
        def run(value: AcademicLiveSourceCaptureRequest) -> None:
            barrier.wait()
            try:
                outcomes.append(PostgresAcademicLiveSourceStore(database_url=self.database_url).persist(value).status)
            except Exception as exc:  # assertions below retain the typed outcome
                outcomes.append(exc)
        first = threading.Thread(target=run, args=(request,))
        second = threading.Thread(target=run, args=(request,))
        first.start(); second.start(); first.join(); second.join()
        self.assertEqual(sorted(outcomes), ["already_applied", "committed"])
        conflict = replace(
            request,
            source_items=(replace(
                request.source_items[0],
                source_record={"pstSn": "7000", "ttl": "other"},
            ),) + request.source_items[1:],
        )
        outcomes.clear()
        third = threading.Thread(target=run, args=(request,))
        fourth = threading.Thread(target=run, args=(conflict,))
        third.start(); fourth.start(); third.join(); fourth.join()
        self.assertIn("already_applied", outcomes)
        self.assertTrue(any(isinstance(value, AcademicLiveSourceConflictError) for value in outcomes))
