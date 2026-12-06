from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import unittest

from academic_postgres_test_support import (
    ROOT,
    clear_academic_qrs_test_state,
    postgres_test_enabled,
    require_safe_test_database,
)
from noticepilot_academic_schedule_operator_runtime import (
    AcademicScheduleBoardProcessor,
    count_active_academic_feeds,
    render_academic_feed_snapshot,
)
from noticepilot_postgres_direct_feed import (
    provision_direct_feed,
    render_direct_feed,
    resolve_direct_feed,
)
from noticepilot_postgres_persistence import execute_migrations
from noticepilot_qrs_direct_feed import load_qrs_direct_feed_records


REPOSITORY_ROOT = ROOT.parents[1]
SERVER_PYTHON = REPOSITORY_ROOT / "server" / "python"
if str(SERVER_PYTHON) not in sys.path:
    sys.path.insert(0, str(SERVER_PYTHON))

import academic_schedule_operator as operator_cli


def schedule_html(*records: dict[str, object]) -> bytes:
    return (
        "<script>"
        + "".join(
            "scheduleData.push(" + json.dumps(record, ensure_ascii=False) + ");"
            for record in records
        )
        + "</script>"
    ).encode("utf-8")


def schedule_row(
    *,
    pst_sn: str,
    title: str,
    start: str,
    end: str | None = None,
) -> dict[str, object]:
    return {
        "pstSn": pst_sn,
        "ttl": title,
        "etc1Cn": start,
        "etc2Cn": "00:00",
        "etc3Cn": end or start,
        "etc4Cn": "00:00",
    }


def direct_profile() -> dict[str, object]:
    profiles = json.loads((
        ROOT
        / "configs"
        / "noticepilot_default_subscription_profiles.v0.1.json"
    ).read_text(encoding="utf-8"))["profiles"]
    return dict(profiles[0])


@dataclass(frozen=True)
class FeedSelection:
    academic_scope_ids: tuple[str, ...]
    subscription_bundles: tuple[str, ...]
    subscribed_at: str = "2026-01-01T00:00:00Z"


@unittest.skipUnless(
    postgres_test_enabled(),
    "requires NOTICEPILOT_TEST_POSTGRES=true",
)
class PostgresAcademicScheduleOperatorTests(unittest.TestCase):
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

    def _process(
        self,
        *,
        board_id: str,
        body: bytes,
        fetched_at: str = "2026-07-29T00:00:00Z",
    ):
        return AcademicScheduleBoardProcessor.from_database_url(
            self.database_url,
        ).process_board(
            board_id=board_id,
            year=2026,
            requested_url=(
                f"https://www.kangwon.ac.kr/ko/bbs/{board_id}/list.do"
                "?searchYear=2026"
            ),
            body_bytes=body,
            content_type="text/html; charset=utf-8",
            fetched_at=fetched_at,
        )

    def _provision(self, token: str) -> None:
        provision_direct_feed(
            database_url=self.database_url,
            subscription_profile=direct_profile(),
            subscription_bundles=["spring_summer", "fall_winter"],
            token_factory=lambda: token,
            now=lambda: "2026-01-01T00:00:00Z",
        )

    def _counts(self, *tables: str) -> tuple[int, ...]:
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT " + ", ".join(
                    f"(SELECT count(*) FROM noticepilot.{table})"
                    for table in tables
                )
            )
            return tuple(int(value) for value in cursor.fetchone())

    def _render_row_counts(self) -> tuple[int, int, int]:
        return self._counts(
            "feed_snapshot",
            "feed_snapshot_event",
            "subscription_feed_snapshot_history",
        )

    def test_combined_boards_refresh_one_feed_with_scopes_bundles_and_safe_ics(self) -> None:
        token = "A" * 43
        self._provision(token)
        before = render_academic_feed_snapshot(
            database_url=self.database_url,
            token=token,
        )
        self.assertIsNotNone(before)
        assert before is not None
        self.assertEqual(before.event_count, 0)
        render_rows_before = self._render_row_counts()

        first = self._process(
            board_id="714",
            body=schedule_html(schedule_row(
                pst_sn="714101",
                title="1학기 개강",
                start="2026-03-03",
            )),
        )
        second = self._process(
            board_id="873",
            body=schedule_html(schedule_row(
                pst_sn="873201",
                title="2학기 수강신청",
                start="2026-08-12",
                end="2026-08-14",
            )),
        )
        after = render_academic_feed_snapshot(
            database_url=self.database_url,
            token=token,
        )
        self.assertIsNotNone(after)
        assert after is not None

        self.assertEqual(
            (first.capture_status, first.activation_statuses),
            ("committed", ("created",)),
        )
        self.assertEqual(
            (second.capture_status, second.activation_statuses),
            ("committed", ("created",)),
        )
        self.assertEqual(
            (before.feed_id, before.profile_id, before.token_fingerprint),
            (after.feed_id, after.profile_id, after.token_fingerprint),
        )
        self.assertEqual(after.event_count, 2)
        self.assertNotEqual(before.ics_sha256, after.ics_sha256)
        self.assertEqual(render_rows_before, (0, 0, 0))
        self.assertEqual(self._render_row_counts(), render_rows_before)

        resolved = resolve_direct_feed(database_url=self.database_url, token=token)
        self.assertIsNotNone(resolved)
        assert resolved is not None
        records = load_qrs_direct_feed_records(
            database_url=self.database_url,
            resolved_feed=resolved,
        )
        self.assertEqual(
            {
                (
                    record.academic_scope_id,
                    record.subscription_bundle,
                    record.event.summary,
                )
                for record in records
            },
            {
                ("chuncheon_samcheok", "spring_summer", "1학기 개강"),
                ("gangneung_wonju", "fall_winter", "2학기 수강신청"),
            },
        )
        self.assertEqual(
            [record.event.summary for record in load_qrs_direct_feed_records(
                database_url=self.database_url,
                resolved_feed=FeedSelection(
                    academic_scope_ids=("chuncheon_samcheok",),
                    subscription_bundles=("spring_summer",),
                ),
            )],
            ["1학기 개강"],
        )
        self.assertEqual(
            [record.event.summary for record in load_qrs_direct_feed_records(
                database_url=self.database_url,
                resolved_feed=FeedSelection(
                    academic_scope_ids=("gangneung_wonju",),
                    subscription_bundles=("fall_winter",),
                ),
            )],
            ["2학기 수강신청"],
        )

        rendered = render_direct_feed(database_url=self.database_url, token=token)
        self.assertIsNotNone(rendered)
        assert rendered is not None
        unfolded = rendered.body.replace(b"\r\n ", b"")
        self.assertEqual(unfolded.count(b"BEGIN:VEVENT\r\n"), 2)
        for record in records:
            self.assertIn(
                f"UID:{record.event.calendar_event_id}@noticepilot\r\n".encode(),
                unfolded,
            )
        self.assertIn(
            b"DESCRIPTION:\xec\xb6\x9c\xec\xb2\x98: https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=714101\r\n",
            unfolded,
        )
        self.assertIn(
            b"DESCRIPTION:\xec\xb6\x9c\xec\xb2\x98: https://www.kangwon.ac.kr/ko/bbs/873/detail.do?pstSn=873201\r\n",
            unfolded,
        )
        self.assertNotIn(b"\r\nURL:", unfolded)

    def test_review_only_capture_binds_without_receipt_or_feed_membership(self) -> None:
        token = "B" * 43
        self._provision(token)
        before = render_direct_feed(database_url=self.database_url, token=token)
        self.assertIsNotNone(before)
        assert before is not None

        result = self._process(
            board_id="714",
            body=schedule_html(schedule_row(
                pst_sn="714301",
                title="미확인 학사 일정",
                start="2026-04-17",
            )),
        )
        after = render_direct_feed(database_url=self.database_url, token=token)
        self.assertIsNotNone(after)
        assert after is not None

        self.assertEqual(
            (
                result.capture_status,
                result.bound,
                result.activated,
                result.review_only,
                result.activation_statuses,
            ),
            ("committed", 1, 0, 1, ()),
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT resolution_status, resolution_review_state, "
                "auto_activation_eligible "
                "FROM noticepilot.academic_live_source_authority_binding"
            )
            self.assertEqual(
                cursor.fetchone(),
                ("unresolved", "requires_review", False),
            )
        self.assertEqual(
            self._counts("academic_authority_activation_receipt"),
            (0,),
        )
        self.assertEqual(before.event_count, 0)
        self.assertEqual(after.event_count, 0)
        self.assertEqual(before.body, after.body)

    def test_exact_replay_and_later_observation_reuse_one_event_uid_and_sequence(self) -> None:
        token = "C" * 43
        body = schedule_html(schedule_row(
            pst_sn="714401",
            title="1학기 개강",
            start="2026-03-03",
        ))
        self._provision(token)

        first = self._process(board_id="714", body=body)
        first_render = render_direct_feed(database_url=self.database_url, token=token)
        self.assertIsNotNone(first_render)
        assert first_render is not None
        exact_replay = self._process(board_id="714", body=body)
        replay_counts = self._counts(
            "academic_live_source_capture",
            "academic_live_source_capture_item",
            "academic_live_source_authority_binding",
            "academic_authority_activation_receipt",
            "academic_calendar_event_activation",
            "academic_calendar_event_head",
        )
        later = self._process(
            board_id="714",
            body=body,
            fetched_at="2026-07-30T00:00:00Z",
        )
        later_render = render_direct_feed(database_url=self.database_url, token=token)
        self.assertIsNotNone(later_render)
        assert later_render is not None

        self.assertEqual(first.activation_statuses, ("created",))
        self.assertEqual(exact_replay.capture_status, "already_applied")
        self.assertEqual(exact_replay.activation_statuses, ("already_applied",))
        self.assertEqual(replay_counts, (1, 1, 1, 1, 1, 1))
        self.assertEqual(later.capture_status, "committed")
        self.assertIn(later.activation_statuses, (("reused",), ("already_applied",)))
        self.assertEqual(
            self._counts(
                "academic_live_source_capture",
                "academic_live_source_capture_item",
                "academic_live_source_authority_binding",
                "academic_authority_activation_receipt",
                "academic_calendar_event_activation",
                "academic_calendar_event_head",
            ),
            (2, 2, 2, 2, 1, 1),
        )
        self.assertEqual(first_render.event_count, 1)
        self.assertEqual(later_render.event_count, 1)
        self.assertEqual(first_render.body, later_render.body)
        unfolded = later_render.body.replace(b"\r\n ", b"")
        self.assertEqual(unfolded.count(b"UID:"), 1)
        self.assertEqual(unfolded.count(b"SEQUENCE:0\r\n"), 1)

    def test_eligible_activation_without_feed_maps_cli_verification_to_skipped(self) -> None:
        result = self._process(
            board_id="873",
            body=schedule_html(schedule_row(
                pst_sn="873501",
                title="2학기 수강신청",
                start="2026-08-12",
                end="2026-08-14",
            )),
        )

        self.assertEqual(result.activation_statuses, ("created",))
        self.assertEqual(count_active_academic_feeds(database_url=self.database_url), 0)
        details, before = operator_cli._before_feed_verification(
            self.database_url,
            None,
        )
        self.assertIsNone(before)
        self.assertEqual(
            details,
            {"status": "skipped_no_active_feed", "activeFeedCount": 0},
        )
