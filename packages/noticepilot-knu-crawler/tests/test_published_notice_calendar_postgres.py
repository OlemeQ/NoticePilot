from __future__ import annotations

import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from typing import Any

from academic_postgres_test_support import (
    ROOT,
    clear_published_notice_calendar,
    clear_published_notice_subscription,
    postgres_test_enabled,
    require_postgres_17_test_database,
)
from noticepilot_published_notice_campus import (
    CAMPUS_PREFERENCE_SCHEMA_VERSION,
    PublishedNoticeCampusPreference,
)
from noticepilot_postgres_persistence import execute_migrations
from noticepilot_published_notice_calendar import (
    ListingCheckpointUpdate,
    NoticeListing,
    PublishedNoticeCalendarError,
    validate_notice_listing,
)
from noticepilot_published_notice_ics import (
    project_personal_published_notice_entries,
    serialize_personal_published_notice_calendar_ics,
)
from persistence.postgres_published_notice_calendar_store import (
    PostgresPublishedNoticeCalendarStore,
    PublishedNoticeCalendarStoreConflict,
    PublishedNoticeCalendarStoreError,
)
from noticepilot_published_notice_subscription import (
    create_published_notice_subscription,
)


INSTITUTION_ID = "kangwon.ac.kr"
_CAMPUS_UNSET = object()


def seed_campus_preference_revision(
    *,
    database_url: str,
    feed_id: str,
    preference: PublishedNoticeCampusPreference,
    created_at: str,
) -> None:
    """Seed current migration state without restoring a retired operator API."""

    import psycopg

    payload = {
        "schemaVersion": preference.schema_version,
        "selectedCampuses": list(preference.selected_campuses),
        "includeAll": preference.include_all,
        "includeUnknown": preference.include_unknown,
    }
    with psycopg.connect(database_url) as connection:
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO noticepilot.published_notice_feed_campus_preference_revision (
                  feed_id, preference_revision, revision_schema_version,
                  preference_schema_version, selected_campuses, include_all,
                  include_unknown, preference_payload,
                  payload_fingerprint_sha256, created_at
                ) VALUES (%s, 1, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s, %s)
                """,
                (
                    feed_id,
                    "noticepilot.publishedNoticeCampusPreferenceRevision.v0.1",
                    preference.schema_version,
                    json.dumps(list(preference.selected_campuses)),
                    preference.include_all,
                    preference.include_unknown,
                    json.dumps(payload),
                    "0" * 64,
                    created_at,
                ),
            )
            cursor.execute(
                """
                INSERT INTO noticepilot.published_notice_feed_campus_preference_head (
                  feed_id, current_revision, updated_at
                ) VALUES (%s, 1, %s)
                """,
                (feed_id, created_at),
            )


def listing(
    *,
    board_id: str = "720",
    notice_id: str = "9199",
    title: str = "Synthetic notice 9199",
    published_date: str = "2026-07-28",
    host: str = "www.kangwon.ac.kr",
    observed_at: str = "2026-08-16T00:00:00Z",
    campus_label: object = _CAMPUS_UNSET,
) -> NoticeListing:
    detail_url = (
        "https://biz.kangwon.ac.kr/biz/community/notice.do"
        f"?mode=view&articleNo={notice_id}&article.offset=0&articleLimit=10"
        if board_id == "biz-community-notice"
        else f"https://{host}/ko/bbs/{board_id}/detail.do?pstSn={notice_id}"
    )
    payload: dict[str, object] = {
            "schemaVersion": (
                "noticepilot.noticeListing.v0.1"
                if campus_label is _CAMPUS_UNSET
                else "noticepilot.noticeListing.v0.2"
            ),
            "institutionId": INSTITUTION_ID,
            "boardId": board_id,
            "noticeId": notice_id,
            "title": title,
            "publishedDate": published_date,
            "detailUrl": detail_url,
            "observedAt": observed_at,
        }
    if campus_label is not _CAMPUS_UNSET:
        payload["campusLabel"] = campus_label
    return validate_notice_listing(payload)


def checkpoint_update(
    *,
    board_id: str = "720",
    expected_generation: int | None = None,
    frontier_notice_ids: tuple[str, ...] = ("9199", "9198", "9197"),
    observed_at: str = "2026-08-16T00:00:00Z",
) -> ListingCheckpointUpdate:
    return ListingCheckpointUpdate(
        institution_id=INSTITUTION_ID,
        board_id=board_id,
        expected_generation=expected_generation,
        next_frontier_notice_ids=frontier_notice_ids,
        bootstrap_completed=True,
        observed_at=observed_at,
    )


class PublishedNoticeCalendarStoreValidationTests(unittest.TestCase):
    def forbidden_store(self) -> tuple[PostgresPublishedNoticeCalendarStore, list[int]]:
        calls: list[int] = []

        def forbidden_connection() -> object:
            calls.append(1)
            raise AssertionError("invalid input must fail before SQL")

        return (
            PostgresPublishedNoticeCalendarStore(
                "postgresql://unused.invalid/noticepilot_test",
                connection_factory=forbidden_connection,
            ),
            calls,
        )

    def test_rejects_unknown_or_mixed_scope_before_connecting(self) -> None:
        store, calls = self.forbidden_store()

        with self.assertRaises(PublishedNoticeCalendarStoreError):
            store.apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="716",
                listings=(),
                checkpoint_update=None,
            )
        with self.assertRaises(PublishedNoticeCalendarStoreError):
            store.apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="720",
                listings=(listing(board_id="721", notice_id="8199"),),
                checkpoint_update=None,
            )
        with self.assertRaises(PublishedNoticeCalendarStoreError):
            store.list_entries(INSTITUTION_ID, ("720", "716"))
        with self.assertRaises(PublishedNoticeCalendarStoreError):
            store.list_entries(INSTITUTION_ID, (["720"],))  # type: ignore[list-item]

        self.assertEqual(calls, [])

    def test_rejects_duplicate_identity_and_checkpoint_scope_before_sql(self) -> None:
        store, calls = self.forbidden_store()
        item = listing()

        with self.assertRaises(PublishedNoticeCalendarStoreError):
            store.apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="720",
                listings=(item, item),
                checkpoint_update=None,
            )
        with self.assertRaises(PublishedNoticeCalendarStoreError):
            store.apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="720",
                listings=(item,),
                checkpoint_update=checkpoint_update(board_id="721"),
            )

        self.assertEqual(calls, [])

    def test_revalidates_listing_contract_before_connecting(self) -> None:
        store, calls = self.forbidden_store()
        corrupted = replace(listing(), title="  Synthetic   notice 9199  ")

        with self.assertRaises((PublishedNoticeCalendarStoreError, PublishedNoticeCalendarError)):
            store.apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="720",
                listings=(corrupted,),
                checkpoint_update=None,
            )

        self.assertEqual(calls, [])

    def test_prepare_observations_preserves_v2_campus_companion(self) -> None:
        projections = PostgresPublishedNoticeCalendarStore._prepare_observations(
            INSTITUTION_ID,
            "720",
            (listing(campus_label="춘천 삼척"),),
            None,
        )

        self.assertEqual(
            projections[0].campus.campuses,
            ("chuncheon", "samcheok"),
        )

    def test_equal_time_divergence_counts_conflict_without_sql_update(self) -> None:
        executed: list[str] = []
        entry_row = (
            "noticepilot.publishedNoticeCalendarEntry.v0.1",
            INSTITUTION_ID,
            "720",
            "9199",
            "30a6041967042addcaa55d5a8dbd9ff673d4532af9e29faa7cef2fd2ae5b4c5b"
            "@noticepilot",
            "Synthetic notice 9199",
            "2026-07-28",
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199",
            0,
            "2026-08-16T00:00:00Z",
            "2026-08-16T00:00:00Z",
            "2026-08-16T00:00:00Z",
            None,
            None,
            None,
            None,
        )

        class Cursor:
            result: object = None

            def __enter__(self) -> "Cursor":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def execute(self, query: object, _parameters: object = None) -> None:
                sql = str(query)
                executed.append(sql)
                if "SELECT notice_id" in sql:
                    self.result = [("9199",)]
                elif "FROM noticepilot.published_notice_calendar_entry" in sql:
                    self.result = entry_row
                else:
                    self.result = None

            def fetchone(self) -> object:
                return self.result

            def fetchall(self) -> list[tuple[str]]:
                return self.result if isinstance(self.result, list) else []

        class Connection:
            cursor_value = Cursor()

            def transaction(self) -> object:
                return nullcontext()

            def cursor(self) -> Cursor:
                return self.cursor_value

            def close(self) -> None:
                return None

        store = PostgresPublishedNoticeCalendarStore(
            "postgresql://unused.invalid/noticepilot_test",
            connection_factory=Connection,
        )

        result = store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(listing(title="Equal-time divergent title"),),
            checkpoint_update=None,
        )

        self.assertEqual(result.conflicts, 1)
        self.assertFalse(any(sql.lstrip().startswith("UPDATE") for sql in executed))


@unittest.skipUnless(postgres_test_enabled(), "requires NOTICEPILOT_TEST_POSTGRES=true")
class PublishedNoticeCalendarPostgresIntegrationTests(unittest.TestCase):
    def test_business_notice_source_persists_entry_and_checkpoint(self) -> None:
        board_id = "biz-community-notice"
        business_listing = listing(
            board_id=board_id,
            notice_id="569131",
            title="2026학년도 2학기 취업 안내",
            published_date="2026-08-21",
            campus_label="춘천",
        )

        result = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id=board_id,
            listings=(business_listing,),
            checkpoint_update=checkpoint_update(
                board_id=board_id,
                frontier_notice_ids=("569131", "569129", "569024"),
            ),
        )

        stored = self.store.list_entries(INSTITUTION_ID, (board_id,))[0]
        checkpoint = self.store.load_checkpoint(INSTITUTION_ID, board_id)
        self.assertEqual((result.inserted, result.updated), (1, 0))
        self.assertEqual(
            (stored.board_id, stored.notice_id, stored.summary, stored.start_date),
            (board_id, "569131", business_listing.title, "2026-08-21"),
        )
        self.assertEqual(
            checkpoint.frontier_notice_ids,
            ("569131", "569129", "569024"),
        )

    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.database_url = os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
        connection = psycopg.connect(cls.database_url)
        try:
            require_postgres_17_test_database(connection)
            execute_migrations(connection, ROOT)
        finally:
            connection.close()

    def setUp(self) -> None:
        import psycopg

        connection = psycopg.connect(self.database_url)
        try:
            clear_published_notice_calendar(connection)
            clear_published_notice_subscription(connection)
        finally:
            connection.close()
        self.store = PostgresPublishedNoticeCalendarStore(self.database_url)

    def test_v2_campus_companion_persists_and_changes_sequence_once(self) -> None:
        first = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(listing(campus_label="춘천"),),
            checkpoint_update=None,
        )
        changed = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(
                listing(
                    campus_label="춘천 삼척",
                    observed_at="2026-08-16T01:00:00Z",
                ),
            ),
            checkpoint_update=None,
        )

        stored = self.store.list_entries(INSTITUTION_ID, ("720",))[0]
        self.assertEqual((first.inserted, changed.updated), (1, 1))
        self.assertEqual(stored.sequence, 1)
        self.assertEqual(
            stored.campus.campuses,
            ("chuncheon", "samcheok"),
        )

    def test_campus_preference_revision_is_immutable_and_loadable(self) -> None:
        provision = create_published_notice_subscription(
            database_url=self.database_url,
            calendar_name="NoticePilot campus test",
            board_ids=("720", "721"),
            profile_id_factory=lambda: "subprof_" + "a" * 32,
            feed_id_factory=lambda: "feed_" + "b" * 32,
            token_factory=lambda: "C" * 43,
            now=lambda: "2026-08-17T00:00:00Z",
        )
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=True,
        )

        seed_campus_preference_revision(
            database_url=self.database_url,
            feed_id=provision.feed_id,
            preference=preference,
            created_at="2026-08-17T00:00:00Z",
        )

        self.assertEqual(
            self.store.load_campus_preference(provision.feed_id),
            preference,
        )
        import psycopg

        connection = psycopg.connect(self.database_url)
        try:
            with self.assertRaises(psycopg.Error):
                with connection.transaction(), connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE noticepilot.published_notice_feed_campus_preference_revision "
                        "SET include_unknown = FALSE WHERE feed_id = %s",
                        (provision.feed_id,),
                    )
        finally:
            connection.close()

    def test_persisted_campus_preference_filters_and_prefixes_personal_ics(self) -> None:
        provision = create_published_notice_subscription(
            database_url=self.database_url,
            calendar_name="NoticePilot personal campus integration",
            board_ids=("720",),
            profile_id_factory=lambda: "subprof_" + "c" * 32,
            feed_id_factory=lambda: "feed_" + "d" * 32,
            token_factory=lambda: "D" * 43,
            now=lambda: "2026-08-17T00:00:00Z",
        )
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=True,
        )
        seed_campus_preference_revision(
            database_url=self.database_url,
            feed_id=provision.feed_id,
            preference=preference,
            created_at="2026-08-17T00:00:00Z",
        )
        source_listings = (
            listing(notice_id="9101", title="춘천 공지", campus_label="춘천"),
            listing(notice_id="9102", title="다중 공지", campus_label="춘천 삼척"),
            listing(notice_id="9103", title="전체 공지", campus_label="전체"),
            listing(notice_id="9104", title="불명확 공지", campus_label=None),
            listing(notice_id="9105", title="삼척 공지", campus_label="삼척"),
        )
        self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=source_listings,
            checkpoint_update=None,
        )

        stored_entries = self.store.list_entries(INSTITUTION_ID, ("720",))
        stored_preference = self.store.load_campus_preference(provision.feed_id)
        projected = project_personal_published_notice_entries(
            entries=stored_entries,
            preference=stored_preference,
        )
        body = serialize_personal_published_notice_calendar_ics(
            calendar_name=provision.calendar_name,
            entries=stored_entries,
            preference=stored_preference,
        ).decode("utf-8")

        projected_by_notice = {item.notice_id: item for item in projected}
        self.assertEqual(
            set(projected_by_notice),
            {"9101", "9102", "9103", "9104"},
        )
        self.assertEqual(
            {
                notice_id: item.summary
                for notice_id, item in projected_by_notice.items()
            },
            {
                "9101": "[춘천] 춘천 공지",
                "9102": "[춘천·삼척] 다중 공지",
                "9103": "[전체] 전체 공지",
                "9104": "[캠퍼스 확인 필요] 불명확 공지",
            },
        )
        self.assertEqual(body.count("BEGIN:VEVENT"), 4)
        self.assertNotIn("삼척 공지", body)
        source_by_notice = {item.notice_id: item for item in stored_entries}
        for notice_id, display in projected_by_notice.items():
            source = source_by_notice[notice_id]
            self.assertEqual(
                (display.uid, display.sequence),
                (source.uid, source.sequence),
            )

    def test_insert_exact_retry_correction_stale_and_equal_time_outcomes(self) -> None:
        original = listing()
        bootstrap = checkpoint_update()

        first = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(original,),
            checkpoint_update=bootstrap,
        )
        retry = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(original,),
            checkpoint_update=bootstrap,
        )
        title_change = listing(
            title="Corrected synthetic title",
            observed_at="2026-08-16T01:00:00Z",
        )
        corrected = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(title_change,),
            checkpoint_update=None,
        )
        date_change = listing(
            title="Corrected synthetic title",
            published_date="2026-07-29",
            observed_at="2026-08-16T02:00:00Z",
        )
        date_result = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(date_change,),
            checkpoint_update=None,
        )
        url_change = listing(
            title="Corrected synthetic title",
            published_date="2026-07-29",
            host="kangwon.ac.kr",
            observed_at="2026-08-16T03:00:00Z",
        )
        url_result = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(url_change,),
            checkpoint_update=None,
        )
        all_change = listing(
            title="Final synthetic title",
            published_date="2026-07-30",
            host="www.kangwon.ac.kr",
            observed_at="2026-08-16T04:00:00Z",
        )
        all_result = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(all_change,),
            checkpoint_update=None,
        )
        stale_result = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(original,),
            checkpoint_update=None,
        )
        stale_equivalent = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(
                replace(all_change, observed_at="2026-08-16T03:30:00Z"),
            ),
            checkpoint_update=None,
        )
        equal_equivalent = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(all_change,),
            checkpoint_update=None,
        )
        equal_divergent = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(replace(all_change, title="Equal-time conflict"),),
            checkpoint_update=None,
        )

        self.assertEqual((first.inserted, first.updated), (1, 0))
        self.assertTrue(first.checkpoint_advanced)
        self.assertEqual(
            (retry.inserted, retry.updated, retry.unchanged),
            (0, 0, 1),
        )
        self.assertFalse(retry.checkpoint_advanced)
        self.assertEqual(corrected.updated, 1)
        self.assertEqual(date_result.updated, 1)
        self.assertEqual(url_result.updated, 1)
        self.assertEqual(all_result.updated, 1)
        self.assertEqual(stale_result.stale, 1)
        self.assertEqual(stale_equivalent.stale, 1)
        self.assertEqual(equal_equivalent.unchanged, 1)
        self.assertEqual(equal_divergent.conflicts, 1)
        stored = self.store.list_entries(INSTITUTION_ID, ("720",))[0]
        self.assertEqual(stored.summary, "Final synthetic title")
        self.assertEqual(stored.start_date, "2026-07-30")
        self.assertEqual(stored.sequence, 4)

    def test_two_boards_order_deterministically_and_omission_preserves_rows(self) -> None:
        newest_720 = listing(notice_id="9201", published_date="2026-07-30")
        older_720 = listing(notice_id="9199", published_date="2026-07-28")
        board_721 = listing(
            board_id="721",
            notice_id="9199",
            title="Synthetic scholarship 9199",
            published_date="2026-07-27",
        )
        self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(newest_720, older_720),
            checkpoint_update=checkpoint_update(
                frontier_notice_ids=("9201", "9199", "9198"),
            ),
        )
        self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="721",
            listings=(board_721,),
            checkpoint_update=checkpoint_update(
                board_id="721",
                frontier_notice_ids=("9199", "9198", "9197"),
            ),
        )

        omission = self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(newest_720,),
            checkpoint_update=None,
        )
        entries = self.store.list_entries(INSTITUTION_ID, ("721", "720"))

        self.assertEqual(omission.preserved, 1)
        self.assertEqual(len(entries), 3)
        self.assertEqual(
            tuple((item.board_id, item.notice_id) for item in entries),
            (("721", "9199"), ("720", "9199"), ("720", "9201")),
        )

    def test_checkpoint_generation_conflict_rolls_back_entry_batch(self) -> None:
        self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(listing(),),
            checkpoint_update=checkpoint_update(),
        )
        stale_update = checkpoint_update(
            expected_generation=99,
            frontier_notice_ids=("9201", "9199", "9198"),
            observed_at="2026-08-16T01:00:00Z",
        )

        with self.assertRaises(PublishedNoticeCalendarStoreConflict):
            self.store.apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="720",
                listings=(listing(notice_id="9201"),),
                checkpoint_update=stale_update,
            )

        self.assertEqual(
            tuple(item.notice_id for item in self.store.list_entries(INSTITUTION_ID, ("720",))),
            ("9199",),
        )
        self.assertEqual(self.store.load_checkpoint(INSTITUTION_ID, "720").generation, 1)

    def test_concurrent_first_write_and_corrections_serialize(self) -> None:
        barrier = threading.Barrier(2)

        def first_writer() -> object:
            barrier.wait(timeout=5)
            return PostgresPublishedNoticeCalendarStore(self.database_url).apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="720",
                listings=(listing(),),
                checkpoint_update=None,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_results = tuple(pool.map(lambda _index: first_writer(), range(2)))

        self.assertEqual(
            sorted((result.inserted, result.unchanged) for result in first_results),
            [(0, 1), (1, 0)],
        )

        correction_barrier = threading.Barrier(2)
        corrections = (
            listing(title="Correction one", observed_at="2026-08-16T01:00:00Z"),
            listing(title="Correction two", observed_at="2026-08-16T02:00:00Z"),
        )

        def correct(item: NoticeListing) -> object:
            correction_barrier.wait(timeout=5)
            return PostgresPublishedNoticeCalendarStore(self.database_url).apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="720",
                listings=(item,),
                checkpoint_update=None,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            correction_results = tuple(pool.map(correct, corrections))

        stored = self.store.list_entries(INSTITUTION_ID, ("720",))[0]
        self.assertEqual(stored.summary, "Correction two")
        self.assertIn(stored.sequence, (1, 2))
        self.assertGreaterEqual(sum(item.updated for item in correction_results), 1)

    def test_database_triggers_reject_destructive_or_nonmonotonic_sql(self) -> None:
        import psycopg

        self.store.apply_observations(
            institution_id=INSTITUTION_ID,
            board_id="720",
            listings=(listing(),),
            checkpoint_update=checkpoint_update(),
        )
        statements = (
            (
                "DELETE FROM noticepilot.published_notice_calendar_entry "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                (INSTITUTION_ID, "720", "9199"),
            ),
            (
                "UPDATE noticepilot.published_notice_calendar_entry SET notice_id = %s "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                ("9999", INSTITUTION_ID, "720", "9199"),
            ),
            (
                "UPDATE noticepilot.published_notice_calendar_entry SET uid = %s "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                ("a" * 64 + "@noticepilot", INSTITUTION_ID, "720", "9199"),
            ),
            (
                "UPDATE noticepilot.published_notice_calendar_entry SET sequence = sequence + 2 "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                (INSTITUTION_ID, "720", "9199"),
            ),
            (
                "UPDATE noticepilot.published_notice_calendar_entry "
                "SET campus_schema_version = %s, campus_scope = 'specific', "
                "campus_ids = '[\"chuncheon\"]'::jsonb, campus_source_label = '춘천' "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                (
                    "noticepilot.publishedNoticeCampusCompanion.v0.1",
                    INSTITUTION_ID,
                    "720",
                    "9199",
                ),
            ),
            (
                "UPDATE noticepilot.published_notice_calendar_entry "
                "SET campus_schema_version = %s, campus_scope = 'unknown', "
                "campus_ids = '[]'::jsonb, campus_source_label = '춘천', "
                "sequence = sequence + 1, last_observed_at = last_observed_at + interval '1 second', "
                "last_changed_at = last_observed_at + interval '1 second' "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                (
                    "noticepilot.publishedNoticeCampusCompanion.v0.1",
                    INSTITUTION_ID,
                    "720",
                    "9199",
                ),
            ),
            (
                "UPDATE noticepilot.published_notice_calendar_entry "
                "SET campus_schema_version = %s, campus_scope = 'specific', "
                "campus_ids = '[\"unknown\"]'::jsonb, campus_source_label = 'unknown', "
                "sequence = sequence + 1, last_observed_at = last_observed_at + interval '1 second', "
                "last_changed_at = last_observed_at + interval '1 second' "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                (
                    "noticepilot.publishedNoticeCampusCompanion.v0.1",
                    INSTITUTION_ID,
                    "720",
                    "9199",
                ),
            ),
            (
                "UPDATE noticepilot.published_notice_calendar_entry "
                "SET first_observed_at = first_observed_at + interval '1 second' "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                (INSTITUTION_ID, "720", "9199"),
            ),
            (
                "UPDATE noticepilot.published_notice_calendar_entry "
                "SET last_observed_at = last_observed_at - interval '1 second' "
                "WHERE institution_id = %s AND board_id = %s AND notice_id = %s",
                (INSTITUTION_ID, "720", "9199"),
            ),
            (
                "DELETE FROM noticepilot.published_notice_collection_checkpoint "
                "WHERE institution_id = %s AND board_id = %s",
                (INSTITUTION_ID, "720"),
            ),
            (
                "UPDATE noticepilot.published_notice_collection_checkpoint SET board_id = %s "
                "WHERE institution_id = %s AND board_id = %s",
                ("721", INSTITUTION_ID, "720"),
            ),
        )
        connection = psycopg.connect(self.database_url)
        try:
            for sql, parameters in statements:
                with self.subTest(sql=sql):
                    with self.assertRaises(psycopg.Error):
                        with connection.transaction():
                            with connection.cursor() as cursor:
                                cursor.execute(sql, parameters)
        finally:
            connection.close()

    def test_injected_transaction_failure_rolls_back_entries_and_checkpoint(self) -> None:
        import psycopg

        database_url = self.database_url

        class FailingCursor:
            def __init__(self, cursor: Any) -> None:
                self.cursor = cursor

            def __enter__(self) -> "FailingCursor":
                self.cursor.__enter__()
                return self

            def __exit__(self, *args: object) -> object:
                return self.cursor.__exit__(*args)

            def execute(self, query: object, parameters: object = None) -> object:
                result = self.cursor.execute(query, parameters)
                if "INSERT INTO noticepilot.published_notice_collection_checkpoint" in str(query):
                    raise RuntimeError("injected transaction failure")
                return result

            def fetchone(self) -> object:
                return self.cursor.fetchone()

            def fetchall(self) -> object:
                return self.cursor.fetchall()

        class FailingConnection:
            def __init__(self) -> None:
                self.connection = psycopg.connect(database_url)

            def transaction(self) -> object:
                return self.connection.transaction()

            def cursor(self) -> FailingCursor:
                return FailingCursor(self.connection.cursor())

            def close(self) -> None:
                self.connection.close()

        failing_store = PostgresPublishedNoticeCalendarStore(
            self.database_url,
            connection_factory=FailingConnection,
        )

        with self.assertRaises(PublishedNoticeCalendarStoreError):
            failing_store.apply_observations(
                institution_id=INSTITUTION_ID,
                board_id="720",
                listings=(listing(), listing(notice_id="9198")),
                checkpoint_update=checkpoint_update(),
            )

        self.assertEqual(self.store.list_entries(INSTITUTION_ID, ("720",)), ())
        self.assertIsNone(self.store.load_checkpoint(INSTITUTION_ID, "720"))


if __name__ == "__main__":
    unittest.main()
