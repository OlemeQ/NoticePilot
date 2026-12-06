from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import unittest

import noticepilot_direct_feed_merge

from noticepilot_direct_feed_ics import DirectFeedEvent
from noticepilot_direct_feed_merge import (
    DirectFeedMergeIntegrityError,
    DirectFeedMergeUnavailableError,
    load_legacy_direct_feed_merge_records,
    merge_direct_feed_records,
)
from noticepilot_qrs_direct_feed import DirectFeedMergeRecord


ROOT = Path(__file__).resolve().parents[1]
EVENT_ID = "evt_" + "1" * 32
REVISION_ID = "evrev_" + "2" * 32
PROJECTION_DIGEST = (
    "a56d666957c3d4b7b65fe64b25957d6b901c94ca49e8a6b739522b94d9061af1"
)


class _Transaction:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.statements: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, values=None):
        self.statements.append((statement, values))

    def fetchall(self):
        return deepcopy(self.rows)


class _Connection:
    def __init__(self, rows):
        self.cursor_value = _Cursor(rows)
        self.closed = False
        self.transaction_count = 0

    def transaction(self):
        self.transaction_count += 1
        return _Transaction()

    def cursor(self):
        return self.cursor_value

    def close(self):
        self.closed = True


def make_event(**changes: object) -> DirectFeedEvent:
    values = {
        "calendar_event_id": EVENT_ID,
        "sequence": 0,
        "summary": "2학기 수강신청",
        "description": "출처: https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=991",
        "canonical_source_url": (
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=991"
        ),
        "all_day": True,
        "start_date": "2026-08-12",
        "end_date": "2026-08-14",
        "start_at": None,
        "end_at": None,
        "revision_recorded_at": "2026-07-29T00:00:00Z",
    }
    values.update(changes)
    return DirectFeedEvent(**values)


def make_metadata_row(**changes: object) -> dict[str, object]:
    projection = {
        "isAllDay": True,
        "normalizedEnd": "2026-08-14",
        "normalizedStart": "2026-08-12",
        "title": "2학기 수강신청",
    }
    values = {
        "calendar_event_id": EVENT_ID,
        "active_revision_id": REVISION_ID,
        "head_generation": 1,
        "academic_scope_id": "chuncheon_samcheok",
        "subscription_bundle": "fall_winter",
        "projection_digest": PROJECTION_DIGEST,
        "activation_head_generation": 1,
        "event_payload": {
            "calendarEventId": EVENT_ID,
            "activeRevisionId": REVISION_ID,
        },
        "revision_payload": {
            "revisionId": REVISION_ID,
            "calendarEventId": EVENT_ID,
            "projection": projection,
        },
    }
    values.update(changes)
    return values


def make_record(
    *,
    event: DirectFeedEvent | None = None,
    **changes: object,
) -> DirectFeedMergeRecord:
    values = {
        "event": event or make_event(),
        "active_revision_id": REVISION_ID,
        "academic_scope_id": "chuncheon_samcheok",
        "subscription_bundle": "fall_winter",
        "projection_fingerprint_sha256": PROJECTION_DIGEST,
    }
    values.update(changes)
    return DirectFeedMergeRecord(**values)


def load_metadata(rows):
    connection = _Connection(rows)
    records = load_legacy_direct_feed_merge_records(
        database_url="postgresql://unused",
        legacy_events=(make_event(),),
        connection_factory=lambda: connection,
    )
    return records, connection


class DirectFeedMergeModuleTests(unittest.TestCase):
    def test_merge_module_exists(self) -> None:
        self.assertTrue(
            (ROOT / "noticepilot_direct_feed_merge.py").is_file(),
            "C-1 must provide the legacy/QRS merge foundation",
        )

    def test_merge_module_exposes_the_c1_public_contract(self) -> None:
        expected = (
            "DirectFeedMergeError",
            "DirectFeedMergeIntegrityError",
            "DirectFeedMergeUnavailableError",
            "load_legacy_direct_feed_merge_records",
            "merge_direct_feed_records",
        )
        missing = [
            name for name in expected
            if not hasattr(noticepilot_direct_feed_merge, name)
        ]
        self.assertEqual(missing, [])


class LegacyDirectFeedMetadataTests(unittest.TestCase):
    def test_empty_legacy_events_do_not_open_a_database_connection(self) -> None:
        connection_calls = []

        records = load_legacy_direct_feed_merge_records(
            database_url="postgresql://unused",
            legacy_events=(),
            connection_factory=lambda: connection_calls.append(True),
        )

        self.assertEqual(records, ())
        self.assertEqual(connection_calls, [])

    def test_one_event_and_one_metadata_row_return_one_exact_record(self) -> None:
        event = make_event()
        records, connection = load_metadata([make_metadata_row()])

        self.assertEqual(
            records,
            (
                DirectFeedMergeRecord(
                    event=event,
                    active_revision_id=REVISION_ID,
                    academic_scope_id="chuncheon_samcheok",
                    subscription_bundle="fall_winter",
                    projection_fingerprint_sha256=PROJECTION_DIGEST,
                ),
            ),
        )
        statements = [statement for statement, _ in connection.cursor_value.statements]
        self.assertEqual(connection.transaction_count, 1)
        self.assertEqual(
            statements[:5],
            [
                "SET TRANSACTION READ ONLY",
                "SET LOCAL statement_timeout = '10s'",
                "SET LOCAL lock_timeout = '3s'",
                "SET LOCAL idle_in_transaction_session_timeout = '10s'",
                "SET LOCAL TIME ZONE 'UTC'",
            ],
        )
        self.assertIn("academic_source_event_binding", statements[-1])
        self.assertIn("LEFT JOIN", statements[-1])
        self.assertTrue(connection.closed)

    def test_legacy_event_missing_metadata_fails_closed(self) -> None:
        with self.assertRaises(DirectFeedMergeIntegrityError):
            load_metadata([])

    def test_duplicate_metadata_rows_fail_closed(self) -> None:
        row = make_metadata_row()
        with self.assertRaises(DirectFeedMergeIntegrityError):
            load_metadata([row, row])

    def test_missing_head_fails_closed(self) -> None:
        with self.assertRaises(DirectFeedMergeIntegrityError):
            load_metadata([make_metadata_row(active_revision_id=None)])

    def test_missing_active_activation_fails_closed(self) -> None:
        with self.assertRaises(DirectFeedMergeIntegrityError):
            load_metadata([make_metadata_row(event_payload=None)])

    def test_head_and_activation_generation_mismatch_fails_closed(self) -> None:
        with self.assertRaises(DirectFeedMergeIntegrityError):
            load_metadata([make_metadata_row(activation_head_generation=2)])

    def test_calendar_event_identity_mismatch_fails_closed(self) -> None:
        row = make_metadata_row()
        row["event_payload"]["calendarEventId"] = "evt_" + "9" * 32
        with self.assertRaises(DirectFeedMergeIntegrityError):
            load_metadata([row])

    def test_revision_identity_mismatch_fails_closed(self) -> None:
        for field, value in (
            ("revisionId", "evrev_" + "8" * 32),
            ("calendarEventId", "evt_" + "8" * 32),
        ):
            with self.subTest(field=field):
                row = make_metadata_row()
                row["revision_payload"][field] = value
                with self.assertRaises(DirectFeedMergeIntegrityError):
                    load_metadata([row])

    def test_projection_digest_mismatch_fails_closed(self) -> None:
        row = make_metadata_row()
        row["revision_payload"]["projection"]["title"] = "forged"
        with self.assertRaises(DirectFeedMergeIntegrityError):
            load_metadata([row])

    def test_malformed_projection_payload_is_a_redacted_integrity_error(self) -> None:
        row = make_metadata_row()
        row["revision_payload"]["projection"]["title"] = object()
        with self.assertRaises(DirectFeedMergeIntegrityError) as raised:
            load_metadata([row])
        self.assertIsNone(raised.exception.__cause__)

    def test_database_failure_is_redacted_and_has_no_chained_cause(self) -> None:
        def failing_connection():
            raise RuntimeError("host password SQL statement token")

        with self.assertRaisesRegex(
            DirectFeedMergeUnavailableError,
            "^direct feed merge database is unavailable$",
        ) as raised:
            load_legacy_direct_feed_merge_records(
                database_url="postgresql://unused",
                legacy_events=(make_event(),),
                connection_factory=failing_connection,
            )

        self.assertIsNone(raised.exception.__cause__)


class PureDirectFeedMergeTests(unittest.TestCase):
    def test_both_sources_empty_return_empty(self) -> None:
        self.assertEqual(merge_direct_feed_records((), ()), ())

    def test_legacy_only_returns_legacy_events(self) -> None:
        record = make_record()
        self.assertEqual(merge_direct_feed_records((record,), ()), (record.event,))

    def test_qrs_only_returns_qrs_events(self) -> None:
        record = make_record()
        self.assertEqual(merge_direct_feed_records((), (record,)), (record.event,))

    def test_different_ids_return_both_events(self) -> None:
        legacy = make_record()
        qrs = make_record(
            event=make_event(calendar_event_id="evt_" + "3" * 32),
        )
        self.assertEqual(
            merge_direct_feed_records((legacy,), (qrs,)),
            (legacy.event, qrs.event),
        )

    def test_same_id_and_identical_record_return_one_event(self) -> None:
        record = make_record()
        self.assertEqual(
            merge_direct_feed_records((record,), (record,)),
            (record.event,),
        )

    def assert_source_conflict(
        self,
        legacy: DirectFeedMergeRecord,
        qrs: DirectFeedMergeRecord,
    ) -> None:
        with self.assertRaisesRegex(
            DirectFeedMergeIntegrityError,
            "^direct feed event source conflict$",
        ) as raised:
            merge_direct_feed_records((legacy,), (qrs,))
        self.assertIsNone(raised.exception.__cause__)

    def test_same_id_and_revision_mismatch_fail_closed(self) -> None:
        self.assert_source_conflict(
            make_record(),
            make_record(active_revision_id="evrev_" + "4" * 32),
        )

    def test_same_id_and_scope_mismatch_fail_closed(self) -> None:
        self.assert_source_conflict(
            make_record(),
            make_record(academic_scope_id="gangneung_wonju"),
        )

    def test_same_id_and_bundle_mismatch_fail_closed(self) -> None:
        self.assert_source_conflict(
            make_record(),
            make_record(subscription_bundle="spring_summer"),
        )

    def test_same_id_and_projection_fingerprint_mismatch_fail_closed(self) -> None:
        self.assert_source_conflict(
            make_record(),
            make_record(projection_fingerprint_sha256="f" * 64),
        )

    def test_same_id_and_sequence_mismatch_fail_closed(self) -> None:
        self.assert_source_conflict(
            make_record(),
            make_record(event=make_event(sequence=1)),
        )

    def test_same_id_and_source_description_mismatch_fail_closed(self) -> None:
        self.assert_source_conflict(
            make_record(),
            make_record(event=make_event(description="different source")),
        )

    def test_same_id_and_date_mismatch_fail_closed(self) -> None:
        self.assert_source_conflict(
            make_record(),
            make_record(event=make_event(end_date="2026-08-15")),
        )

    def test_duplicate_id_inside_legacy_source_fails_closed(self) -> None:
        first = make_record()
        second = replace(first, event=make_event(summary="duplicate"))
        with self.assertRaises(DirectFeedMergeIntegrityError):
            merge_direct_feed_records((first, second), ())

    def test_duplicate_id_inside_qrs_source_fails_closed(self) -> None:
        first = make_record()
        second = replace(first, event=make_event(summary="duplicate"))
        with self.assertRaises(DirectFeedMergeIntegrityError):
            merge_direct_feed_records((), (first, second))


if __name__ == "__main__":
    unittest.main()
