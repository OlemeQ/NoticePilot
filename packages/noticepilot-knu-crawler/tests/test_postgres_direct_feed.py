from __future__ import annotations

from pathlib import Path
import hashlib
import json
import unittest
import os
import sys
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from noticepilot_existing_crawler_academic_adapter import adapt_existing_crawler_output
from noticepilot_postgres_direct_feed import persist_existing_crawler_academic_input
from noticepilot_postgres_direct_feed import DirectFeedPersistenceError
from noticepilot_postgres_direct_feed import ResolvedDirectFeed
from noticepilot_postgres_direct_feed import load_direct_feed_events
from noticepilot_postgres_direct_feed import provision_direct_feed, render_direct_feed, resolve_direct_feed
from noticepilot_postgres_direct_feed import DirectFeedIntegrityError
from noticepilot_postgres_direct_feed import DirectFeedUnavailableError
from noticepilot_postgres_direct_feed import _direct_profile
import noticepilot_postgres_direct_feed as direct_feed
from noticepilot_existing_crawler_academic_adapter import ExistingCrawlerAcademicInput

from academic_postgres_test_support import clear_academic_qrs_test_state, postgres_test_enabled


def academic_parent_source_payload(*, source_ordinal: int = 1) -> dict[str, object]:
    schedule = json.loads(
        (
            ROOT
            / "configs"
            / "academic_parent_schedules"
            / "knu_2026_academic_calendar.v0.1.json"
        ).read_text(encoding="utf-8")
    )
    row = next(
        row
        for row in schedule["rows"]
        if row["sourceOrdinal"] == source_ordinal
    )
    return {
        "schemaVersion": "noticepilot.publicAcademicBetaSeedRecord.v0.1",
        "officialSchedulePageUrl": "https://www.kangwon.ac.kr/ko/bbs/714/list.do",
        "parentDocument": schedule["parentDocument"],
        "parentRowId": row["parentRowId"],
        "row": row,
    }


class _RowsCursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.query_projects_payload = False

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, _sql: str, _params: object = None) -> None:
        if "FROM noticepilot.academic_source_event_binding" in _sql:
            self.query_projects_payload = "s.payload" in _sql
        return None

    def fetchall(self):
        if self.query_projects_payload:
            return self.rows
        return [row[:-1] for row in self.rows]


class _ReadTransaction:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _RowsConnection:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.cursor_instance = _RowsCursor(rows)

    def transaction(self):
        return _ReadTransaction()

    def cursor(self):
        return self.cursor_instance

    def close(self) -> None:
        return None


def _resolved_feed(*, subscribed_at: str = "2026-01-01T00:00:00+09:00"):
    return direct_feed.ResolvedDirectFeed(
        profile={},
        academic_scope_ids=("chuncheon_samcheok",),
        subscription_bundles=("spring_summer",),
        subscribed_at=subscribed_at,
        feed_id="feed_" + "a" * 32,
        calendar_name="학사일정",
        status="active",
    )


def _academic_parent_row(
    *,
    payload: dict[str, object] | None = None,
    canonical_url: str = "https://www.kangwon.ac.kr/ko/bbs/714/list.do",
    projection_url: str = "https://www.kangwon.ac.kr/ko/bbs/714/list.do",
    source_post_id: str | None = None,
) -> tuple[object, ...]:
    source_payload = payload or academic_parent_source_payload()
    parent_row_id = source_payload["parentRowId"]
    projection = {
        "id": "acadparentcand_" + "a" * 32,
        "title": "1학기 수강신청",
        "normalizedStart": "2026-02-23",
        "normalizedEnd": "2026-02-25",
        "isAllDay": True,
        "eventType": "academic_schedule",
        "targetActor": "student",
        "sourceUrl": projection_url,
        "description": "강원대학교 2026학년도 학사력",
    }
    value = ExistingCrawlerAcademicInput(
        source_notice_id="acadparentsrc_" + "a" * 32,
        source_post_id=str(parent_row_id),
        title="1학기 수강신청",
        source_url=canonical_url,
        published_at=None,
        observed_at="2026-01-01T00:00:00+00:00",
        content_hash="a" * 64,
        academic_scope_id="chuncheon_samcheok",
        subscription_bundle="spring_summer",
        event_projection=projection,
        source_payload=source_payload,
        projection_digest="b" * 64,
    )
    event_id = "evt_" + "a" * 32
    event, revision, authority, _expected_revision, _expected_generation = (
        direct_feed._payloads(value, event_id, None)
    )
    return (
        event_id,
        "chuncheon_samcheok",
        "spring_summer",
        revision["revisionId"],
        event,
        revision,
        authority,
        canonical_url,
        source_post_id or str(parent_row_id),
        source_payload,
    )


class DirectFeedAcademicParentProjectionUnitTests(unittest.TestCase):
    def _load_all(
        self,
        row: tuple[object, ...],
        *,
        subscribed_at: str = "2026-01-01T00:00:00+09:00",
    ):
        return direct_feed.load_direct_feed_events(
            database_url="unused",
            resolved_feed=_resolved_feed(subscribed_at=subscribed_at),
            connection_factory=lambda: _RowsConnection([row]),
        )

    def _load(self, row: tuple[object, ...]):
        return self._load_all(row)[0]

    def test_valid_parent_seed_is_not_cut_off_by_subscription_date(self) -> None:
        events = self._load_all(
            _academic_parent_row(),
            subscribed_at="2026-03-01T00:00:00+09:00",
        )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].summary, "1학기 수강신청")

    def test_invalid_seed_shape_cannot_bypass_subscription_cutoff(self) -> None:
        payload = academic_parent_source_payload()
        payload["parentDocument"]["sha256"] = "0" * 64

        events = self._load_all(
            _academic_parent_row(payload=payload),
            subscribed_at="2026-03-01T00:00:00+09:00",
        )

        self.assertEqual(events, ())

    def test_unapproved_parent_row_cannot_bypass_subscription_cutoff(self) -> None:
        payload = academic_parent_source_payload(source_ordinal=10)

        events = self._load_all(
            _academic_parent_row(payload=payload),
            subscribed_at="2026-03-01T00:00:00+09:00",
        )

        self.assertEqual(events, ())

    def test_nested_parent_seed_projects_only_canonical_714_homepage(self) -> None:
        event = self._load(_academic_parent_row())

        self.assertEqual(
            event.canonical_source_url,
            "https://www.kangwon.ac.kr/ko/bbs/714/list.do",
        )
        self.assertIn(
            "출처: https://www.kangwon.ac.kr/ko/bbs/714/list.do",
            event.description,
        )
        payload = academic_parent_source_payload()
        self.assertEqual(
            payload["parentDocument"]["sha256"],
            "fda08ec20952def1617595f83aefa5c75cf34877a118939a4daf99d89625953e",
        )
        self.assertNotEqual(
            event.canonical_source_url,
            payload["parentDocument"]["officialDownloadUrl"],
        )

    def test_missing_or_altered_nested_parent_document_is_not_projected(self) -> None:
        payload = academic_parent_source_payload()
        missing = deepcopy(payload)
        del missing["parentDocument"]
        altered = deepcopy(payload)
        altered["parentDocument"]["sha256"] = "0" * 64

        for invalid in (missing, altered):
            with self.subTest(payload=invalid):
                event = self._load(_academic_parent_row(payload=invalid))
                self.assertIsNone(event.canonical_source_url)
                self.assertNotIn("출처:", event.description)

    def test_top_level_only_or_conflicting_aliases_are_not_projected(self) -> None:
        nested = academic_parent_source_payload()
        top_level_only = {
            "schemaVersion": nested["schemaVersion"],
            "officialSchedulePageUrl": nested["officialSchedulePageUrl"],
            "parentDocumentId": nested["parentDocument"]["parentDocumentId"],
            "parentDocumentSha256": nested["parentDocument"]["sha256"],
            "parentRowId": nested["parentRowId"],
            "row": nested["row"],
        }
        conflicting = deepcopy(nested)
        conflicting["parentDocumentId"] = "different-document"
        conflicting["parentDocumentSha256"] = "0" * 64

        for invalid in (top_level_only, conflicting):
            with self.subTest(payload=invalid):
                self.assertIsNone(
                    self._load(_academic_parent_row(payload=invalid)).canonical_source_url
                )

    def test_operator_pdf_arbitrary_and_projection_mismatch_urls_are_not_projected(self) -> None:
        payload = academic_parent_source_payload()
        invalid_rows = (
            _academic_parent_row(
                canonical_url=(
                    "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026"
                )
            ),
            _academic_parent_row(
                canonical_url=payload["parentDocument"]["officialDownloadUrl"]
            ),
            _academic_parent_row(
                canonical_url="https://www.kangwon.ac.kr/ko/bbs/714/other.do"
            ),
            _academic_parent_row(
                projection_url="https://www.kangwon.ac.kr/ko/bbs/714/detail.do"
            ),
            _academic_parent_row(source_post_id="different-parent-row"),
        )

        for row in invalid_rows:
            with self.subTest(url=row[7]):
                self.assertIsNone(self._load(row).canonical_source_url)

    def test_existing_general_notice_detail_url_policy_is_preserved(self) -> None:
        row = list(_academic_parent_row())
        row[7] = "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=900001"
        row[8] = "900001"
        row[9] = {"schemaVersion": "existing-crawler"}

        event = self._load(tuple(row))

        self.assertEqual(
            event.canonical_source_url,
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=900001",
        )

    def test_consumer_uses_the_same_registry_resolver_as_the_seed_producer(self) -> None:
        seed = __import__("noticepilot_public_academic_beta_seed")
        self.assertTrue(
            hasattr(seed, "resolve_public_academic_beta_schedule_page"),
            "shared strict registry resolver is missing",
        )
        resolved_url = "https://authority.example.invalid/714/list.do"
        payload = academic_parent_source_payload()
        payload["officialSchedulePageUrl"] = resolved_url

        with patch.object(
            seed,
            "resolve_public_academic_beta_schedule_page",
            return_value=resolved_url,
        ):
            event = self._load(
                _academic_parent_row(
                    payload=payload,
                    canonical_url=resolved_url,
                    projection_url=resolved_url,
                )
            )

        self.assertEqual(event.canonical_source_url, resolved_url)


class _RecordingTransaction:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _RecordingCursor:
    def __init__(self) -> None:
        self.executions: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, values=None):
        self.executions.append((statement, values))

    def fetchall(self):
        return []


class _RecordingConnection:
    def __init__(self) -> None:
        self.cursor_value = _RecordingCursor()
        self.closed = False

    def transaction(self):
        return _RecordingTransaction()

    def cursor(self):
        return self.cursor_value

    def close(self):
        self.closed = True


class PostgresDirectFeedMigrationTests(unittest.TestCase):
    def test_direct_feed_companion_migration_declares_only_binding_and_preference_tables(self) -> None:
        sql = (ROOT / "migrations" / "postgresql" / "0004_academic_direct_feed_companions.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE noticepilot.academic_source_event_binding", sql)
        self.assertIn("CREATE TABLE noticepilot.academic_subscription_preference", sql)
        self.assertNotIn("CREATE TABLE noticepilot.feed_snapshot", sql)

    def test_task5_migration_registers_direct_feed_and_unique_token_hash(self) -> None:
        sql = (ROOT / "migrations" / "postgresql" / "0005_academic_direct_feed_registration.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE noticepilot.academic_direct_feed_registration", sql)
        self.assertIn("subscription_feed_token_hash_unique_idx", sql)
        self.assertNotIn("feed_snapshot", sql)


def direct_profile() -> dict[str, object]:
    import json
    root = Path(__file__).resolve().parents[1]
    profile = json.loads((root / "configs" / "noticepilot_default_subscription_profiles.v0.1.json").read_text())["profiles"][0]
    profile["campusSelection"]["selectedCampuses"] = ["chuncheon", "samcheok"]
    profile["campusSelection"]["includeAllCampusEvents"] = False
    profile["campusSelection"]["includeUnknownCampusEvents"] = False
    return profile


class DirectFeedProvisioningUnitTests(unittest.TestCase):
    def test_event_query_is_scoped_by_subscription_before_fetchall(self) -> None:
        connection = _RecordingConnection()
        resolved_feed = ResolvedDirectFeed(
            profile={},
            academic_scope_ids=("chuncheon_samcheok", "gangneung_wonju"),
            subscription_bundles=("spring_summer", "fall_winter"),
            subscribed_at="2026-07-27T00:00:00Z",
            feed_id="feed_" + "1" * 32,
            calendar_name="NoticePilot",
            status="active",
        )

        events = load_direct_feed_events(
            database_url="postgresql://unused",
            resolved_feed=resolved_feed,
            connection_factory=lambda: connection,
        )

        self.assertEqual(events, ())
        query, parameters = connection.cursor_value.executions[-1]
        normalized_query = " ".join(query.split())
        self.assertTrue(
            "b.academic_scope_id = ANY(%s)" in normalized_query,
            "event query must filter academic scopes before fetchall",
        )
        self.assertTrue(
            "b.subscription_bundle = ANY(%s)" in normalized_query,
            "event query must filter subscription bundles before fetchall",
        )
        self.assertEqual(
            parameters,
            (
                ["chuncheon_samcheok", "gangneung_wonju"],
                ["both", "spring_summer", "fall_winter"],
            ),
        )
        self.assertTrue(connection.closed)

    def test_direct_profile_derives_deterministic_academic_scopes_from_both_campus_groups(self) -> None:
        profile = direct_profile()
        profile["campusSelection"]["selectedCampuses"] = ["gangneung_wonju", "chuncheon"]
        _validated, scopes, _fingerprint = _direct_profile(profile)
        self.assertEqual(scopes, ("chuncheon_samcheok", "gangneung_wonju"))

        profile["campusSelection"]["selectedCampuses"] = ["gangneung_wonju"]
        _validated, scopes, _fingerprint = _direct_profile(profile)
        self.assertEqual(scopes, ("gangneung_wonju",))

    def test_user_bundle_both_is_rejected_before_database_connection(self) -> None:
        with self.assertRaises(ValueError):
            provision_direct_feed(database_url="postgresql://invalid", subscription_profile=direct_profile(), subscription_bundles=["both"])

    def test_connection_error_is_sanitized(self) -> None:
        def failing_connection():
            raise RuntimeError("driver host password port SQL raw-token")
        with self.assertRaises(DirectFeedUnavailableError) as raised:
            provision_direct_feed(database_url="unused", subscription_profile=direct_profile(), subscription_bundles=["spring_summer"], connection_factory=failing_connection)
        self.assertEqual(str(raised.exception), "academic direct-feed database is unavailable")
        self.assertIsNone(raised.exception.__cause__)

    def test_render_connection_error_is_sanitized(self) -> None:
        def failing_connection():
            raise RuntimeError("driver host password port SQL raw-token")

        with self.assertRaises(DirectFeedUnavailableError) as raised:
            render_direct_feed(database_url="unused", token="A" * 43, connection_factory=failing_connection)

        self.assertEqual(str(raised.exception), "academic direct-feed database is unavailable")
        self.assertIsNone(raised.exception.__cause__)


@unittest.skipUnless(postgres_test_enabled(), "requires NOTICEPILOT_TEST_POSTGRES=true")
class PostgresDirectFeedPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg
        cls.database_url = os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
        cls.connection = psycopg.connect(cls.database_url)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        clear_academic_qrs_test_state(self.connection)
        root = Path(__file__).resolve().parents[3]
        notice = __import__("json").loads((root / "test-corpus/fixtures/knu-crawler-v0.4.4/normalized-notice-720.sample.json").read_text())
        candidate = __import__("json").loads((root / "test-corpus/fixtures/knu-rule-candidates-v0.4/knu-720-900001.candidates.sample.json").read_text())["candidates"][0]
        self.value = adapt_existing_crawler_output(notice, candidate, academic_scope_id="chuncheon_samcheok", subscription_bundle="spring_summer")

    def _value_with_projection(self, **changes: object):
        projection = {**self.value.event_projection, **changes}
        return replace(
            self.value,
            event_projection=projection,
            projection_digest=hashlib.sha256(
                json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
        )

    def _provision(self, token: str, bundles: list[str] | None = None) -> None:
        provision_direct_feed(
            database_url=self.database_url,
            subscription_profile=direct_profile(),
            subscription_bundles=bundles or ["spring_summer"],
            token_factory=lambda: token,
            now=lambda: "2026-07-27T00:00:00Z",
        )

    def _seed_public_beta(self, observed_at: str = "2026-01-01T00:00:00+00:00"):
        from noticepilot_public_academic_beta_seed import seed_public_academic_beta

        return seed_public_academic_beta(
            database_url=self.database_url,
            observed_at=observed_at,
        )

    def _public_seed_counts(self) -> tuple[int, ...]:
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT "
                "(SELECT count(*) FROM noticepilot.source_notice "
                " WHERE source_notice_id LIKE 'acadparentsrc_%'), "
                "(SELECT count(*) FROM noticepilot.academic_source_event_binding "
                " WHERE source_notice_id LIKE 'acadparentsrc_%'), "
                "(SELECT count(*) FROM noticepilot.academic_calendar_event_activation "
                " WHERE event_payload->>'canonicalSourceNoticeId' LIKE 'acadparentsrc_%'), "
                "(SELECT count(*) FROM noticepilot.academic_calendar_event_head h "
                " JOIN noticepilot.academic_calendar_event_activation a "
                "   ON a.calendar_event_id=h.calendar_event_id "
                "  AND a.revision_id=h.active_revision_id "
                " WHERE a.event_payload->>'canonicalSourceNoticeId' LIKE 'acadparentsrc_%'), "
                "(SELECT COALESCE(max(source_revision),0) FROM noticepilot.source_notice "
                " WHERE source_notice_id LIKE 'acadparentsrc_%'), "
                "(SELECT COALESCE(sum(h.head_generation),0) "
                " FROM noticepilot.academic_calendar_event_head h "
                " JOIN noticepilot.academic_calendar_event_activation a "
                "   ON a.calendar_event_id=h.calendar_event_id "
                "  AND a.revision_id=h.active_revision_id "
                " WHERE a.event_payload->>'canonicalSourceNoticeId' LIKE 'acadparentsrc_%')"
            )
            return tuple(int(value) for value in cursor.fetchone())

    def _public_seed_source_state(self) -> list[tuple[object, ...]]:
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT source_notice_id,source_post_id,canonical_source_url,"
                "content_hash,source_revision,payload,fetched_at,updated_at "
                "FROM noticepilot.source_notice "
                "WHERE source_notice_id LIKE 'acadparentsrc_%' "
                "ORDER BY source_notice_id"
            )
            return cursor.fetchall()

    def test_public_beta_seed_first_run_rerun_and_bundle_membership(self) -> None:
        first = self._seed_public_beta()
        first_counts = self._public_seed_counts()
        first_source_state = self._public_seed_source_state()
        second = self._seed_public_beta("2026-01-02T00:00:00+00:00")
        second_counts = self._public_seed_counts()

        self.assertEqual(first.seed_row_count, 10)
        self.assertEqual(first.seeded_count, 10)
        self.assertEqual(first.already_applied_count, 0)
        self.assertEqual(first_counts, (10, 10, 10, 10, 1, 10))
        self.assertEqual(second.operation_status, "already_applied")
        self.assertEqual(second.seeded_count, 0)
        self.assertEqual(second.already_applied_count, 10)
        self.assertEqual(second_counts, first_counts)
        self.assertEqual(self._public_seed_source_state(), first_source_state)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT subscription_bundle,count(*) "
                "FROM noticepilot.academic_source_event_binding "
                "WHERE source_notice_id LIKE 'acadparentsrc_%' "
                "GROUP BY subscription_bundle ORDER BY subscription_bundle"
            )
            self.assertEqual(
                cursor.fetchall(),
                [("fall_winter", 4), ("spring_summer", 6)],
            )

    def test_public_beta_seed_resumes_source_and_activation_partials(self) -> None:
        from noticepilot_public_academic_beta_seed import (
            build_public_academic_beta_seed_inputs,
        )

        values = build_public_academic_beta_seed_inputs(
            observed_at="2026-01-01T00:00:00+00:00"
        )
        context_token = direct_feed._PUBLIC_ACADEMIC_SEED_WRITE.set(True)
        try:
            with self.assertRaises(DirectFeedPersistenceError):
                persist_existing_crawler_academic_input(
                    values[0],
                    database_url=self.database_url,
                    failure_point="after_source_upsert",
                )
            with self.assertRaises(DirectFeedPersistenceError):
                persist_existing_crawler_academic_input(
                    values[1],
                    database_url=self.database_url,
                    failure_point="after_activation",
                )
        finally:
            direct_feed._PUBLIC_ACADEMIC_SEED_WRITE.reset(context_token)

        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT a.calendar_event_id "
                "FROM noticepilot.academic_calendar_event_activation a "
                "JOIN noticepilot.academic_calendar_event_head h "
                "  ON h.calendar_event_id=a.calendar_event_id "
                " AND h.active_revision_id=a.revision_id "
                " AND h.head_generation=a.head_generation "
                "WHERE a.event_payload->>'canonicalSourceNoticeId'=%s",
                (values[1].source_notice_id,),
            )
            orphan_event_id = cursor.fetchone()[0]

        result = self._seed_public_beta("2026-01-02T00:00:00+00:00")

        self.assertEqual(result.operation_status, "seeded")
        self.assertEqual(result.seed_row_count, 10)
        self.assertEqual(result.seeded_count, 10)
        self.assertEqual(result.already_applied_count, 0)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT calendar_event_id "
                "FROM noticepilot.academic_source_event_binding "
                "WHERE source_notice_id=%s",
                (values[1].source_notice_id,),
            )
            binding_row = cursor.fetchone()

        self.assertIsNotNone(binding_row)
        assert binding_row is not None
        self.assertEqual(binding_row[0], orphan_event_id)
        self.assertEqual(self._public_seed_counts(), (10, 10, 10, 10, 1, 10))
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*),max(head_generation) "
                "FROM noticepilot.academic_calendar_event_activation "
                "WHERE event_payload->>'canonicalSourceNoticeId'=%s",
                (values[1].source_notice_id,),
            )
            self.assertEqual(cursor.fetchone(), (1, 1))

    def test_public_beta_seed_identity_conflict_precheck_writes_nothing(self) -> None:
        from noticepilot_public_academic_beta_seed import (
            build_public_academic_beta_seed_inputs,
        )

        values = build_public_academic_beta_seed_inputs(
            observed_at="2026-01-01T00:00:00+00:00"
        )
        self._seed_public_beta()
        with self.connection.cursor() as cursor:
            cursor.execute(
                "UPDATE noticepilot.source_notice SET content_hash=%s "
                "WHERE source_notice_id=%s",
                ("0" * 64, values[-1].source_notice_id),
            )
        self.connection.commit()
        before = self._public_seed_counts()
        before_source_state = self._public_seed_source_state()

        with self.assertRaisesRegex(
            DirectFeedPersistenceError,
            "^seed_identity_conflict$",
        ):
            self._seed_public_beta("2026-01-02T00:00:00+00:00")

        self.assertEqual(self._public_seed_counts(), before)
        self.assertEqual(self._public_seed_source_state(), before_source_state)

    def test_public_beta_ics_keeps_full_seed_after_subscription_cutoff(self) -> None:
        from noticepilot_public_academic_beta_seed import (
            build_public_academic_beta_seed_inputs,
        )

        values = build_public_academic_beta_seed_inputs(
            observed_at="2026-01-01T00:00:00+00:00"
        )
        self._seed_public_beta()
        token = "U" * 43
        provision_direct_feed(
            database_url=self.database_url,
            subscription_profile=direct_profile(),
            subscription_bundles=["spring_summer", "fall_winter"],
            token_factory=lambda: token,
            now=lambda: "2026-08-17T00:00:00+09:00",
        )

        canonical = render_direct_feed(database_url=self.database_url, token=token)

        self.assertIsNotNone(canonical)
        assert canonical is not None
        unfolded = canonical.body.replace(b"\r\n ", b"")
        self.assertEqual(canonical.event_count, 10)
        self.assertIn(
            b"https://www.kangwon.ac.kr/ko/bbs/714/list.do",
            unfolded,
        )
        operator_url = (
            "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026"
        )
        pdf_url = values[0].source_payload["parentDocument"]["officialDownloadUrl"]
        self.assertNotIn(operator_url.encode(), unfolded)
        self.assertNotIn(str(pdf_url).encode(), unfolded)

        for invalid_url in (operator_url, str(pdf_url)):
            with self.subTest(invalid_url=invalid_url):
                with self.connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE noticepilot.source_notice "
                        "SET canonical_source_url=%s "
                        "WHERE source_notice_id LIKE %s",
                        (invalid_url, "acadparentsrc_%"),
                    )
                self.connection.commit()
                rendered = render_direct_feed(
                    database_url=self.database_url,
                    token=token,
                )
                self.assertIsNotNone(rendered)
                assert rendered is not None
                invalid_unfolded = rendered.body.replace(b"\r\n ", b"")
                self.assertNotIn(invalid_url.encode(), invalid_unfolded)

    def test_first_and_identical_observation_are_idempotent(self) -> None:
        first = persist_existing_crawler_academic_input(self.value, database_url=self.database_url)
        later = replace(self.value, observed_at="2026-07-10T02:30:00+00:00")
        second = persist_existing_crawler_academic_input(later, database_url=self.database_url)
        self.assertEqual(first.calendar_event_id, second.calendar_event_id)
        self.assertEqual(first.active_revision_id, second.active_revision_id)
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT count(*), min(source_revision), min(created_at), max(fetched_at) FROM noticepilot.source_notice")
            self.assertEqual(cursor.fetchone()[:2], (1, 1))
            cursor.execute("SELECT count(*) FROM noticepilot.academic_source_event_binding")
            self.assertEqual(cursor.fetchone()[0], 1)
            cursor.execute("SELECT count(*) FROM noticepilot.feed_snapshot")
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_content_only_change_does_not_advance_event(self) -> None:
        first = persist_existing_crawler_academic_input(self.value, database_url=self.database_url)
        changed = replace(self.value, content_hash="d" * 64, source_payload={**self.value.source_payload, "contentHash": "d" * 64})
        second = persist_existing_crawler_academic_input(changed, database_url=self.database_url)
        self.assertEqual(first.active_revision_id, second.active_revision_id)
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT source_revision FROM noticepilot.source_notice")
            self.assertEqual(cursor.fetchone()[0], 2)

    def test_projection_change_reuses_event_and_advances_revision(self) -> None:
        first = persist_existing_crawler_academic_input(self.value, database_url=self.database_url)
        projection = {**self.value.event_projection, "title": "changed"}
        changed = replace(self.value, event_projection=projection, projection_digest="e" * 64)
        second = persist_existing_crawler_academic_input(changed, database_url=self.database_url)
        self.assertEqual(first.calendar_event_id, second.calendar_event_id)
        self.assertNotEqual(first.active_revision_id, second.active_revision_id)
        self.assertEqual(second.head_generation, 2)

    def test_retry_after_source_or_activation_stage_failure_does_not_duplicate_event(self) -> None:
        with self.assertRaises(DirectFeedPersistenceError):
            persist_existing_crawler_academic_input(self.value, database_url=self.database_url, failure_point="after_source_upsert")
        first = persist_existing_crawler_academic_input(self.value, database_url=self.database_url)
        with self.assertRaises(DirectFeedPersistenceError):
            persist_existing_crawler_academic_input(self.value, database_url=self.database_url, failure_point="after_activation")
        retry = persist_existing_crawler_academic_input(self.value, database_url=self.database_url)
        self.assertEqual(first.calendar_event_id, retry.calendar_event_id)
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM noticepilot.academic_calendar_event_activation")
            self.assertEqual(cursor.fetchone()[0], 1)

    def test_provisioning_persists_hash_only_and_resolves_active_context(self) -> None:
        token = "A" * 43
        result = provision_direct_feed(database_url=self.database_url, subscription_profile=direct_profile(), subscription_bundles=["fall_winter", "spring_summer"], token_factory=lambda: token, now=lambda: "2026-07-27T00:00:00+09:00")
        self.assertEqual(result.subscription_path, f"/calendar/postgres/{token}.ics")
        self.assertFalse(hasattr(result, "token"))
        resolved = resolve_direct_feed(database_url=self.database_url, token=token)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.subscription_bundles, ("spring_summer", "fall_winter"))
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT current_snapshot_id, etag, token_prefix, token_hash_sha256 FROM noticepilot.subscription_feed")
            row = cursor.fetchone()
            self.assertEqual(row[:2], (None, None))
            self.assertEqual(row[2], row[3][:12])
            self.assertNotIn(token, str(row))

    def test_provisioning_persists_gangneung_wonju_scope(self) -> None:
        profile = direct_profile()
        profile["campusSelection"]["selectedCampuses"] = ["gangneung_wonju"]
        provision_direct_feed(
            database_url=self.database_url,
            subscription_profile=profile,
            subscription_bundles=["spring_summer"],
            token_factory=lambda: "J" * 43,
            now=lambda: "2026-07-27T00:00:00Z",
        )
        resolved = resolve_direct_feed(database_url=self.database_url, token="J" * 43)
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved.academic_scope_ids, ("gangneung_wonju",))
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT academic_scope_ids FROM noticepilot.academic_subscription_preference")
            self.assertEqual(cursor.fetchone()[0], ["gangneung_wonju"])

    def test_provisioning_persists_combined_scopes_in_canonical_order(self) -> None:
        profile = direct_profile()
        profile["campusSelection"]["selectedCampuses"] = ["gangneung_wonju", "chuncheon"]
        provision_direct_feed(
            database_url=self.database_url,
            subscription_profile=profile,
            subscription_bundles=["spring_summer"],
            token_factory=lambda: "K" * 43,
            now=lambda: "2026-07-27T00:00:00Z",
        )
        resolved = resolve_direct_feed(database_url=self.database_url, token="K" * 43)
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(
            resolved.academic_scope_ids,
            ("chuncheon_samcheok", "gangneung_wonju"),
        )
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT academic_scope_ids FROM noticepilot.academic_subscription_preference")
            self.assertEqual(
                cursor.fetchone()[0],
                ["chuncheon_samcheok", "gangneung_wonju"],
            )

    def test_preference_scope_constraint_rejects_noncanonical_or_unknown_arrays(self) -> None:
        invalid_scope_arrays = (
            [],
            ["gangneung_wonju", "chuncheon_samcheok"],
            ["unknown"],
            ["chuncheon_samcheok", "chuncheon_samcheok"],
        )
        for index, scope_ids in enumerate(invalid_scope_arrays, start=1):
            with self.subTest(scope_ids=scope_ids):
                with self.connection.transaction(), self.connection.cursor() as cursor:
                    profile_id = f"profile-invalid-{index}"
                    cursor.execute(
                        "INSERT INTO noticepilot.subscription_profile_revision "
                        "(profile_id, profile_revision, institution_id, status, payload, profile_fingerprint_sha256, created_at, updated_at) "
                        "VALUES (%s, 1, 'kangwon', 'active', '{}'::jsonb, %s, now(), now())",
                        (profile_id, "a" * 64),
                    )
                    with self.assertRaises(Exception):
                        with self.connection.transaction():
                            cursor.execute(
                                "INSERT INTO noticepilot.academic_subscription_preference "
                                "(profile_id, profile_revision, academic_scope_ids, subscription_bundles, subscribed_at, created_at, updated_at) "
                                "VALUES (%s, 1, %s::jsonb, '[\"spring_summer\"]'::jsonb, now(), now(), now())",
                                (profile_id, json.dumps(scope_ids)),
                            )

    def test_existing_registration_conflicts_without_generating_a_token(self) -> None:
        provision_direct_feed(database_url=self.database_url, subscription_profile=direct_profile(), subscription_bundles=["spring_summer"], token_factory=lambda: "A" * 43, now=lambda: "2026-07-27T00:00:00Z")
        calls = 0
        def token_factory() -> str:
            nonlocal calls
            calls += 1
            return "B" * 43
        with self.assertRaises(Exception):
            provision_direct_feed(database_url=self.database_url, subscription_profile=direct_profile(), subscription_bundles=["spring_summer"], token_factory=token_factory, now=lambda: "2026-07-27T00:00:00Z")
        self.assertEqual(calls, 0)

    def test_provisioning_failure_points_roll_back_all_task5_rows(self) -> None:
        for point in ("after_profile_revision", "after_profile_head", "after_academic_preference", "after_subscription_feed", "after_direct_feed_registration", "before_commit"):
            with self.subTest(point=point):
                with self.assertRaises(Exception):
                    provision_direct_feed(database_url=self.database_url, subscription_profile=direct_profile(), subscription_bundles=["spring_summer"], token_factory=lambda: "C" * 43, now=lambda: "2026-07-27T00:00:00Z", failure_point=point)
                with self.connection.cursor() as cursor:
                    cursor.execute("SELECT (SELECT count(*) FROM noticepilot.subscription_profile_revision), (SELECT count(*) FROM noticepilot.subscription_profile_head), (SELECT count(*) FROM noticepilot.academic_subscription_preference), (SELECT count(*) FROM noticepilot.subscription_feed), (SELECT count(*) FROM noticepilot.academic_direct_feed_registration), (SELECT count(*) FROM noticepilot.feed_snapshot), (SELECT count(*) FROM noticepilot.subscription_feed_snapshot_history)")
                    self.assertEqual(cursor.fetchone(), (0, 0, 0, 0, 0, 0, 0))

    def test_invalid_token_factory_values_write_nothing(self) -> None:
        for value in ("A" * 31, "A" * 257, "A" * 31 + "=", "A" * 31 + " ", "", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    provision_direct_feed(database_url=self.database_url, subscription_profile=direct_profile(), subscription_bundles=["spring_summer"], token_factory=lambda value=value: value, now=lambda: "2026-07-27T00:00:00Z")
                with self.connection.cursor() as cursor:
                    cursor.execute("SELECT count(*) FROM noticepilot.subscription_feed")
                    self.assertEqual(cursor.fetchone()[0], 0)

    def test_registered_feed_missing_preference_is_integrity_not_not_found(self) -> None:
        token = "D" * 43
        provision_direct_feed(database_url=self.database_url, subscription_profile=direct_profile(), subscription_bundles=["spring_summer"], token_factory=lambda: token, now=lambda: "2026-07-27T00:00:00Z")
        with self.connection.cursor() as cursor:
            cursor.execute("DELETE FROM noticepilot.academic_subscription_preference")
        self.connection.commit()
        with self.assertRaises(DirectFeedIntegrityError):
            resolve_direct_feed(database_url=self.database_url, token=token)

    def test_malformed_unknown_and_inactive_tokens_return_none(self) -> None:
        self.assertIsNone(resolve_direct_feed(database_url=self.database_url, token="bad"))
        self.assertIsNone(resolve_direct_feed(database_url=self.database_url, token="Z" * 43))
        token = "F" * 43
        provision_direct_feed(database_url=self.database_url, subscription_profile=direct_profile(), subscription_bundles=["spring_summer"], token_factory=lambda: token, now=lambda: "2026-07-27T00:00:00Z")
        with self.connection.cursor() as cursor:
            cursor.execute("UPDATE noticepilot.subscription_feed SET status='paused'")
        self.connection.commit()
        self.assertIsNone(resolve_direct_feed(database_url=self.database_url, token=token))

    def test_exact_profile_and_preference_reuse_creates_first_replacement_feed(self) -> None:
        profile = direct_profile()
        provision_direct_feed(database_url=self.database_url, subscription_profile=profile, subscription_bundles=["spring_summer"], token_factory=lambda: "G" * 43, now=lambda: "2026-07-01T00:00:00Z")
        with self.connection.cursor() as cursor:
            cursor.execute("DELETE FROM noticepilot.subscription_feed")
        self.connection.commit()
        result = provision_direct_feed(database_url=self.database_url, subscription_profile=profile, subscription_bundles=["spring_summer"], token_factory=lambda: "H" * 43, now=lambda: "2026-07-27T00:00:00Z")
        self.assertEqual(result.subscribed_at, "2026-07-01 00:00:00+00:00")

    def test_task4_to_task6_renders_provisioned_all_day_event(self) -> None:
        value = self._value_with_projection(
            title="Synthetic academic schedule",
            normalizedStart="2026-08-03",
            normalizedEnd="2026-08-03",
            isAllDay=True,
        )
        persisted = persist_existing_crawler_academic_input(value, database_url=self.database_url)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "UPDATE noticepilot.source_notice SET canonical_source_url=%s WHERE source_notice_id=%s",
                ("https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=900001", value.source_notice_id),
            )
        self.connection.commit()
        token = "V" * 43
        self._provision(token)

        rendered = render_direct_feed(database_url=self.database_url, token=token)
        repeated = render_direct_feed(database_url=self.database_url, token=token)

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 1)
        self.assertEqual(rendered.body, repeated.body)
        self.assertEqual(rendered.body.count(b"BEGIN:VEVENT\r\n"), 1)
        self.assertIn(f"UID:{persisted.calendar_event_id}@noticepilot\r\n".encode(), rendered.body)
        self.assertIn(b"DTEND;VALUE=DATE:20260804\r\n", rendered.body)
        unfolded = rendered.body.replace(b"\r\n ", b"")
        self.assertIn(
            "DESCRIPTION:출처: https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=900001\r\n".encode(),
            unfolded,
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT (SELECT count(*) FROM noticepilot.feed_snapshot), "
                "(SELECT count(*) FROM noticepilot.feed_snapshot_event), "
                "(SELECT count(*) FROM noticepilot.subscription_feed_snapshot_history)"
            )
            self.assertEqual(cursor.fetchone(), (0, 0, 0))

    def test_membership_uses_event_end_not_observation_time(self) -> None:
        value = self._value_with_projection(
            normalizedStart="2026-07-26",
            normalizedEnd="2026-07-27",
            isAllDay=True,
        )
        persist_existing_crawler_academic_input(value, database_url=self.database_url)
        token = "W" * 43
        self._provision(token)

        rendered = render_direct_feed(database_url=self.database_url, token=token)

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 1)

    def test_all_day_event_ending_before_subscription_is_excluded(self) -> None:
        value = self._value_with_projection(
            normalizedStart="2026-07-25",
            normalizedEnd="2026-07-26",
            isAllDay=True,
        )
        persist_existing_crawler_academic_input(value, database_url=self.database_url)
        token = "P" * 43
        self._provision(token)

        rendered = render_direct_feed(database_url=self.database_url, token=token)

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 0)

    def test_timed_membership_uses_timezone_aware_end_instant(self) -> None:
        value = self._value_with_projection(
            normalizedStart="2026-07-26T15:00:00+00:00",
            normalizedEnd="2026-07-27T00:00:00+00:00",
            isAllDay=False,
        )
        persist_existing_crawler_academic_input(value, database_url=self.database_url)
        token = "X" * 43
        self._provision(token)

        rendered = render_direct_feed(database_url=self.database_url, token=token)

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 1)
        self.assertIn(b"DTEND:20260727T000000Z\r\n", rendered.body)

    def test_event_side_both_is_included_once(self) -> None:
        value = self._value_with_projection(
            normalizedStart="2026-08-03",
            normalizedEnd="2026-08-03",
            isAllDay=True,
        )
        value = replace(value, subscription_bundle="both")
        persist_existing_crawler_academic_input(value, database_url=self.database_url)
        token = "Y" * 43
        self._provision(token, ["spring_summer", "fall_winter"])

        rendered = render_direct_feed(database_url=self.database_url, token=token)

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 1)
        self.assertEqual(rendered.body.count(b"BEGIN:VEVENT\r\n"), 1)

    def test_source_missing_and_invalid_canonical_url_do_not_remove_publishable_event(self) -> None:
        value = self._value_with_projection(
            normalizedStart="2026-08-03",
            normalizedEnd="2026-08-03",
            isAllDay=True,
        )
        persist_existing_crawler_academic_input(value, database_url=self.database_url)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "UPDATE noticepilot.source_notice SET status='missing', canonical_source_url=%s WHERE source_notice_id=%s",
                ("https://www.kangwon.ac.kr/ko/bbs/720/list.do?pstSn=900001", value.source_notice_id),
            )
        self.connection.commit()
        token = "Z" * 43
        self._provision(token)

        rendered = render_direct_feed(database_url=self.database_url, token=token)

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 1)
        self.assertNotIn("출처:".encode(), rendered.body)

    def test_invalid_persisted_timed_datetime_is_integrity_error(self) -> None:
        value = self._value_with_projection(
            normalizedStart="2026-08-03T18:00:00",
            normalizedEnd="2026-08-03T19:00:00",
            isAllDay=False,
        )
        persist_existing_crawler_academic_input(value, database_url=self.database_url)
        token = "Q" * 43
        self._provision(token)

        with self.assertRaises(DirectFeedIntegrityError):
            render_direct_feed(database_url=self.database_url, token=token)

    def test_unknown_and_inactive_tokens_do_not_render(self) -> None:
        self.assertIsNone(render_direct_feed(database_url=self.database_url, token="bad"))
        self.assertIsNone(render_direct_feed(database_url=self.database_url, token="R" * 43))
        token = "S" * 43
        self._provision(token)
        with self.connection.cursor() as cursor:
            cursor.execute("UPDATE noticepilot.subscription_feed SET status='paused'")
        self.connection.commit()
        self.assertIsNone(render_direct_feed(database_url=self.database_url, token=token))

    def test_missing_head_for_a_bound_event_is_integrity_error(self) -> None:
        value = self._value_with_projection(
            normalizedStart="2026-08-03",
            normalizedEnd="2026-08-03",
            isAllDay=True,
        )
        persisted = persist_existing_crawler_academic_input(value, database_url=self.database_url)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM noticepilot.academic_calendar_event_head WHERE calendar_event_id=%s",
                (persisted.calendar_event_id,),
            )
        self.connection.commit()
        token = "T" * 43
        self._provision(token)

        with self.assertRaises(DirectFeedIntegrityError):
            render_direct_feed(database_url=self.database_url, token=token)
