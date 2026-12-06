from __future__ import annotations

import hashlib
import importlib
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from academic_postgres_test_support import (
    ROOT,
    clear_published_notice_subscription,
    postgres_test_enabled,
    require_postgres_17_test_database,
)
from noticepilot_postgres_persistence import execute_migrations


TOKEN_A = "A" * 43
TOKEN_B = "B" * 43
TOKEN_C = "C" * 43
NOW_1 = "2026-08-17T00:00:00Z"
NOW_2 = "2026-08-17T01:00:00Z"
NOW_3 = "2026-08-17T02:00:00Z"


def subject():
    try:
        return importlib.import_module("noticepilot_published_notice_subscription")
    except ModuleNotFoundError as exc:
        raise AssertionError(
            "published-notice subscription service is not implemented"
        ) from exc


class PublishedNoticeSubscriptionValidationTests(unittest.TestCase):
    def test_seven_source_business_selection_reaches_persistence_in_canonical_order(self) -> None:
        module = subject()
        connected = False

        def unavailable_after_validation():
            nonlocal connected
            connected = True
            raise RuntimeError("offline test connection")

        board_ids = (
            "504",
            "715",
            "717",
            "719",
            "720",
            "721",
            "biz-community-notice",
        )
        try:
            with self.assertRaises(module.PublishedNoticeSubscriptionUnavailableError):
                module.create_published_notice_subscription(
                    database_url="postgresql://unused.invalid/noticepilot_test",
                    calendar_name="NoticePilot notices",
                    board_ids=board_ids,
                    connection_factory=unavailable_after_validation,
                    token_factory=lambda: TOKEN_A,
                    now=lambda: NOW_1,
                )
        except module.PublishedNoticeSubscriptionValidationError:
            self.fail("seven-source business notice selection is missing")

        self.assertTrue(connected)

    def forbidden_connection(self):
        self.fail("invalid input connected to PostgreSQL")

    def test_create_rejects_invalid_names_and_board_selections_before_sql(self) -> None:
        module = subject()
        invalid_values = (
            ("", ("720",)),
            (" notice", ("720",)),
            ("notice\ncalendar", ("720",)),
            ("n" * 121, ("720",)),
            ("notice", ()),
            ("notice", ("720", "720")),
            ("notice", ("721", "720")),
            ("notice", ("716",)),
            ("notice", ("718",)),
            ("notice", ("999",)),
            ("notice", (720,)),
            ("notice", ("504", "715", "717", "719", "720", "721", "722")),
        )
        for calendar_name, board_ids in invalid_values:
            with self.subTest(calendar_name=calendar_name, board_ids=board_ids):
                try:
                    module.create_published_notice_subscription(
                        database_url="postgresql://unused.invalid/noticepilot_test",
                        calendar_name=calendar_name,
                        board_ids=board_ids,
                        connection_factory=self.forbidden_connection,
                    )
                except module.PublishedNoticeSubscriptionValidationError:
                    pass
                except Exception as error:
                    self.fail(
                        f"invalid selection reached the database boundary: {type(error).__name__}"
                    )
                else:
                    self.fail("invalid selection was accepted")

    def test_every_canonical_order_subset_reaches_the_database_boundary(self) -> None:
        module = subject()
        for board_ids in (
            ("504",),
            ("504", "717", "721"),
            ("715", "719", "720"),
            ("504", "715", "717", "719", "720", "721"),
        ):
            with self.subTest(board_ids=board_ids):
                try:
                    module.create_published_notice_subscription(
                        database_url="postgresql://unused.invalid/noticepilot_test",
                        calendar_name="NoticePilot notices",
                        board_ids=board_ids,
                        connection_factory=self.forbidden_connection,
                        token_factory=lambda: TOKEN_A,
                        now=lambda: NOW_1,
                    )
                except module.PublishedNoticeSubscriptionUnavailableError as raised:
                    self.assertEqual(
                        str(raised),
                        "published-notice subscription database is unavailable",
                    )
                except Exception as error:
                    self.fail(
                        f"valid canonical subset was rejected: {type(error).__name__}"
                    )
                else:
                    self.fail("forbidden database connection unexpectedly succeeded")

    def test_create_rejects_bad_generated_values_before_sql(self) -> None:
        module = subject()
        cases = (
            {"token_factory": lambda: "short"},
            {"profile_id_factory": lambda: "profile-1"},
            {"feed_id_factory": lambda: "feed-1"},
            {"now": lambda: "2026-08-17"},
        )
        for overrides in cases:
            with self.subTest(overrides=tuple(overrides)):
                with self.assertRaises(module.PublishedNoticeSubscriptionValidationError):
                    module.create_published_notice_subscription(
                        database_url="postgresql://unused.invalid/noticepilot_test",
                        calendar_name="NoticePilot notices",
                        board_ids=("720",),
                        connection_factory=self.forbidden_connection,
                        **overrides,
                    )

    def test_invalid_profile_and_token_lookups_fail_before_sql(self) -> None:
        module = subject()
        with self.assertRaises(module.PublishedNoticeSubscriptionValidationError):
            module.get_published_notice_subscription_status(
                database_url="postgresql://unused.invalid/noticepilot_test",
                profile_id="bad-profile",
                connection_factory=self.forbidden_connection,
            )
        self.assertIsNone(
            module.resolve_published_notice_subscription(
                database_url="postgresql://unused.invalid/noticepilot_test",
                token="bad-token",
                connection_factory=self.forbidden_connection,
            )
        )

    def test_database_failures_are_redacted(self) -> None:
        module = subject()

        def unavailable_connection():
            raise RuntimeError("password host SQL raw capability")

        with self.assertRaises(module.PublishedNoticeSubscriptionUnavailableError) as raised:
            module.create_published_notice_subscription(
                database_url="postgresql://unused.invalid/noticepilot_test",
                calendar_name="NoticePilot notices",
                board_ids=("720",),
                connection_factory=unavailable_connection,
                token_factory=lambda: TOKEN_A,
                now=lambda: NOW_1,
            )
        self.assertEqual(
            str(raised.exception),
            "published-notice subscription database is unavailable",
        )
        self.assertIsNone(raised.exception.__cause__)


@unittest.skipUnless(
    postgres_test_enabled(),
    "requires NOTICEPILOT_TEST_POSTGRES=true",
)
class PublishedNoticeSubscriptionPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.database_url = os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
        cls.connection = psycopg.connect(cls.database_url)
        require_postgres_17_test_database(cls.connection)
        execute_migrations(cls.connection, ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        clear_published_notice_subscription(self.connection)

    def tearDown(self) -> None:
        clear_published_notice_subscription(self.connection)

    def create(self, *, token: str = TOKEN_A, boards=("720", "721")):
        return subject().create_published_notice_subscription(
            database_url=self.database_url,
            calendar_name="NoticePilot notices",
            board_ids=boards,
            token_factory=lambda: token,
            now=lambda: NOW_1,
        )

    def test_create_atomically_persists_profile_feed_and_hash_only_token(self) -> None:
        module = subject()

        created = self.create()

        self.assertEqual(created.profile_revision, 1)
        self.assertEqual(created.board_ids, ("720", "721"))
        self.assertEqual(
            created.subscription_path,
            f"/calendar/published/{TOKEN_A}.ics",
        )
        self.assertEqual(created.token_fingerprint, hashlib.sha256(TOKEN_A.encode()).hexdigest()[:12])
        self.assertFalse(hasattr(created, "raw_token"))
        self.assertTrue(created.persists_across_restart)
        status = module.get_published_notice_subscription_status(
            database_url=self.database_url,
            profile_id=created.profile_id,
        )
        self.assertEqual(status.feed_id, created.feed_id)
        self.assertEqual(status.board_ids, ("720", "721"))
        self.assertFalse(hasattr(status, "subscription_path"))
        resolved = module.resolve_published_notice_subscription(
            database_url=self.database_url,
            token=TOKEN_A,
        )
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.profile_id, created.profile_id)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT p.payload,p.profile_fingerprint_sha256,h.current_revision,"
                "f.token_hash_sha256,f.token_prefix,f.current_snapshot_id,f.etag,"
                "r.profile_id "
                "FROM noticepilot.published_notice_feed_registration r "
                "JOIN noticepilot.subscription_feed f ON f.feed_id=r.feed_id "
                "JOIN noticepilot.subscription_profile_head h ON h.profile_id=r.profile_id "
                "JOIN noticepilot.subscription_profile_revision p "
                "ON p.profile_id=h.profile_id AND p.profile_revision=h.current_revision"
            )
            row = cursor.fetchone()
        self.assertEqual(row[0]["schemaVersion"], "noticepilot.publishedNoticeSubscriptionProfile.v0.1")
        self.assertEqual(row[0]["timezone"], "Asia/Seoul")
        self.assertEqual(row[0]["selection"], {"boardIds": ["720", "721"]})
        self.assertEqual(row[1], hashlib.sha256(module.canonical_profile_bytes(row[0])).hexdigest())
        self.assertEqual(row[2], 1)
        self.assertEqual(row[3], hashlib.sha256(TOKEN_A.encode()).hexdigest())
        self.assertIsNone(row[4])
        self.assertIsNone(row[5])
        self.assertIsNone(row[6])
        self.assertEqual(row[7], created.profile_id)
        self.assertNotIn(TOKEN_A, str(row))

    def test_profile_replacement_advances_revision_and_preserves_feed_and_token(self) -> None:
        module = subject()
        created = self.create(boards=("720",))

        replaced = module.replace_published_notice_subscription_profile(
            database_url=self.database_url,
            profile_id=created.profile_id,
            expected_profile_revision=1,
            calendar_name="강원대학교 학생 공지",
            board_ids=("504", "715", "717", "719", "720", "721"),
            now=lambda: NOW_2,
        )

        self.assertEqual(replaced.profile_revision, 2)
        self.assertEqual(replaced.feed_id, created.feed_id)
        self.assertEqual(replaced.token_fingerprint, created.token_fingerprint)
        self.assertEqual(
            replaced.board_ids,
            ("504", "715", "717", "719", "720", "721"),
        )
        resolved = module.resolve_published_notice_subscription(
            database_url=self.database_url,
            token=TOKEN_A,
        )
        self.assertEqual(resolved.profile_revision, 2)
        self.assertEqual(resolved.calendar_name, "강원대학교 학생 공지")
        self.assertEqual(
            resolved.board_ids,
            ("504", "715", "717", "719", "720", "721"),
        )
        retry = module.replace_published_notice_subscription_profile(
            database_url=self.database_url,
            profile_id=created.profile_id,
            expected_profile_revision=1,
            calendar_name="강원대학교 학생 공지",
            board_ids=("504", "715", "717", "719", "720", "721"),
            now=lambda: NOW_3,
        )
        self.assertEqual(retry.profile_revision, 2)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*),max(profile_revision) "
                "FROM noticepilot.subscription_profile_revision"
            )
            self.assertEqual(cursor.fetchone(), (2, 2))
            cursor.execute(
                "SELECT feed_id,token_hash_sha256,token_prefix,calendar_name "
                "FROM noticepilot.subscription_feed"
            )
            feed_row = cursor.fetchone()
        self.assertEqual(feed_row[0], created.feed_id)
        self.assertEqual(feed_row[1], hashlib.sha256(TOKEN_A.encode()).hexdigest())
        self.assertIsNone(feed_row[2])
        self.assertEqual(feed_row[3], "강원대학교 학생 공지")

    def test_stale_profile_replacement_fails_without_mutation(self) -> None:
        module = subject()
        created = self.create(boards=("720",))
        module.replace_published_notice_subscription_profile(
            database_url=self.database_url,
            profile_id=created.profile_id,
            expected_profile_revision=1,
            calendar_name="First update",
            board_ids=("720", "721"),
            now=lambda: NOW_2,
        )

        with self.assertRaises(module.PublishedNoticeSubscriptionConflictError):
            module.replace_published_notice_subscription_profile(
                database_url=self.database_url,
                profile_id=created.profile_id,
                expected_profile_revision=1,
                calendar_name="Stale divergent update",
                board_ids=("721",),
                now=lambda: NOW_3,
            )

        status = module.get_published_notice_subscription_status(
            database_url=self.database_url,
            profile_id=created.profile_id,
        )
        self.assertEqual(status.profile_revision, 2)
        self.assertEqual(status.calendar_name, "First update")
        self.assertEqual(status.board_ids, ("720", "721"))

    def test_profile_replacement_rejects_time_before_latest_feed_change(self) -> None:
        module = subject()
        created = self.create(boards=("720",))
        module.rotate_published_notice_subscription_capability(
            database_url=self.database_url,
            profile_id=created.profile_id,
            token_factory=lambda: TOKEN_B,
            now=lambda: NOW_3,
        )

        try:
            module.replace_published_notice_subscription_profile(
                database_url=self.database_url,
                profile_id=created.profile_id,
                expected_profile_revision=1,
                calendar_name="Past profile update",
                board_ids=("720", "721"),
                now=lambda: NOW_2,
            )
        except Exception as raised:
            self.assertIsInstance(
                raised,
                module.PublishedNoticeSubscriptionValidationError,
            )
        else:
            self.fail("profile update accepted a timestamp before the feed change")

        status = module.get_published_notice_subscription_status(
            database_url=self.database_url,
            profile_id=created.profile_id,
        )
        self.assertEqual(status.profile_revision, 1)
        self.assertEqual(status.calendar_name, "NoticePilot notices")

    def test_concurrent_profile_replacements_serialize_one_winner(self) -> None:
        module = subject()
        created = self.create(boards=("720",))
        barrier = threading.Barrier(2)

        def replace_profile(index: int) -> str:
            barrier.wait(timeout=5)
            try:
                module.replace_published_notice_subscription_profile(
                    database_url=self.database_url,
                    profile_id=created.profile_id,
                    expected_profile_revision=1,
                    calendar_name=f"Concurrent {index}",
                    board_ids=("720", "721") if index == 1 else ("721",),
                    now=lambda: NOW_2,
                )
                return "updated"
            except module.PublishedNoticeSubscriptionConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = tuple(pool.map(replace_profile, (1, 2)))

        self.assertEqual(sorted(results), ["conflict", "updated"])
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*),max(profile_revision) "
                "FROM noticepilot.subscription_profile_revision"
            )
            self.assertEqual(cursor.fetchone(), (2, 2))

    def test_revoke_is_idempotent_and_rotate_reactivates_with_new_token(self) -> None:
        module = subject()
        created = self.create()

        revoked = module.revoke_published_notice_subscription(
            database_url=self.database_url,
            profile_id=created.profile_id,
            now=lambda: NOW_2,
        )
        repeated = module.revoke_published_notice_subscription(
            database_url=self.database_url,
            profile_id=created.profile_id,
            now=lambda: NOW_3,
        )
        self.assertEqual(revoked.status, "revoked")
        self.assertEqual(repeated.updated_at, revoked.updated_at)
        self.assertIsNone(
            module.resolve_published_notice_subscription(
                database_url=self.database_url,
                token=TOKEN_A,
            )
        )

        rotated = module.rotate_published_notice_subscription_capability(
            database_url=self.database_url,
            profile_id=created.profile_id,
            token_factory=lambda: TOKEN_B,
            now=lambda: NOW_3,
        )

        self.assertEqual(rotated.profile_id, created.profile_id)
        self.assertEqual(rotated.feed_id, created.feed_id)
        self.assertEqual(rotated.subscription_path, f"/calendar/published/{TOKEN_B}.ics")
        self.assertIsNone(module.resolve_published_notice_subscription(database_url=self.database_url, token=TOKEN_A))
        self.assertIsNotNone(module.resolve_published_notice_subscription(database_url=self.database_url, token=TOKEN_B))
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT status,token_hash_sha256,token_prefix "
                "FROM noticepilot.subscription_feed"
            )
            row = cursor.fetchone()
        self.assertEqual(row, ("active", hashlib.sha256(TOKEN_B.encode()).hexdigest(), None))

    def test_token_collision_rolls_back_second_subscription(self) -> None:
        module = subject()
        self.create(token=TOKEN_C, boards=("720",))

        with self.assertRaises(module.PublishedNoticeSubscriptionUnavailableError):
            self.create(token=TOKEN_C, boards=("721",))

        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT "
                "(SELECT count(*) FROM noticepilot.subscription_profile_revision),"
                "(SELECT count(*) FROM noticepilot.subscription_profile_head),"
                "(SELECT count(*) FROM noticepilot.subscription_feed),"
                "(SELECT count(*) FROM noticepilot.published_notice_feed_registration)"
            )
            self.assertEqual(cursor.fetchone(), (1, 1, 1, 1))

    def test_database_guards_registration_revision_and_feed_shape(self) -> None:
        self.create()
        statements = (
            "UPDATE noticepilot.subscription_profile_revision "
            "SET payload=jsonb_set(payload, '{calendarName}', '\"tampered\"')",
            "DELETE FROM noticepilot.published_notice_feed_registration",
            "UPDATE noticepilot.subscription_feed SET token_prefix='forbidden'",
        )
        for statement in statements:
            with self.subTest(statement=statement):
                with self.assertRaises(Exception):
                    with self.connection.transaction(), self.connection.cursor() as cursor:
                        cursor.execute(statement)


if __name__ == "__main__":
    unittest.main()
