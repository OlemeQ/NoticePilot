from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from academic_postgres_test_support import (
    ROOT,
    postgres_test_enabled,
    require_postgres_17_test_database,
)
from noticepilot_postgres_persistence import (
    PostgresPersistenceError,
    PostgresPersistenceValidationError,
    discover_postgres_migrations,
    execute_migration,
    execute_migrations,
    file_sha256,
    validate_migration_sql,
)
from persistence.postgres_academic_companion_store import ACADEMIC_MIGRATION_VERSION


MIGRATION = ROOT / "migrations" / "postgresql" / f"{ACADEMIC_MIGRATION_VERSION}.sql"
QRS_DIRECT_FEED_MIGRATION_VERSION = "0009_academic_qrs_direct_feed_integration"
QRS_DIRECT_FEED_MIGRATION = (
    ROOT / "migrations" / "postgresql" / f"{QRS_DIRECT_FEED_MIGRATION_VERSION}.sql"
)
PUBLISHED_NOTICE_MIGRATION_VERSION = "0010_published_notice_calendar"
PUBLISHED_NOTICE_MIGRATION = (
    ROOT / "migrations" / "postgresql" / f"{PUBLISHED_NOTICE_MIGRATION_VERSION}.sql"
)
PUBLISHED_NOTICE_SUBSCRIPTION_MIGRATION_VERSION = (
    "0011_published_notice_subscription"
)
PUBLISHED_NOTICE_SUBSCRIPTION_MIGRATION = (
    ROOT
    / "migrations"
    / "postgresql"
    / f"{PUBLISHED_NOTICE_SUBSCRIPTION_MIGRATION_VERSION}.sql"
)
PUBLISHED_NOTICE_CAMPUS_MIGRATION_VERSION = (
    "0012_published_notice_campus_companion"
)
PUBLISHED_NOTICE_CAMPUS_MIGRATION = (
    ROOT
    / "migrations"
    / "postgresql"
    / f"{PUBLISHED_NOTICE_CAMPUS_MIGRATION_VERSION}.sql"
)
BUSINESS_NOTICE_MIGRATION_VERSION = "0014_business_notice_source"
BUSINESS_NOTICE_MIGRATION = (
    ROOT
    / "migrations"
    / "postgresql"
    / f"{BUSINESS_NOTICE_MIGRATION_VERSION}.sql"
)


class AcademicPostgresMigrationContractTests(unittest.TestCase):
    def test_existing_migration_authority_discovers_academic_migration_in_order(self) -> None:
        migrations = discover_postgres_migrations(ROOT)
        self.assertEqual([path.name for path in migrations], [
            "0001_s29_initial.sql",
            "0002_general_notice_s2_incremental_outcomes.sql",
            "0003_academic_companion_atomic_activation.sql",
            "0004_academic_direct_feed_companions.sql",
            "0005_academic_direct_feed_registration.sql",
            "0006_academic_live_source_observation.sql",
            "0007_academic_parent_authority_resolution.sql",
            "0008_academic_authority_activation_link.sql",
            "0009_academic_qrs_direct_feed_integration.sql",
            "0010_published_notice_calendar.sql",
            "0011_published_notice_subscription.sql",
            "0012_published_notice_campus_companion.sql",
            "0013_published_notice_six_board_expansion.sql",
            "0014_business_notice_source.sql",
        ])
        self.assertFalse((ROOT / "migrations" / "postgres").exists())

    def test_business_notice_migration_passes_the_additive_migration_validator(self) -> None:
        try:
            validate_migration_sql(
                BUSINESS_NOTICE_MIGRATION.read_text(encoding="utf-8"),
                migration_version=BUSINESS_NOTICE_MIGRATION_VERSION,
            )
        except PostgresPersistenceValidationError as error:
            self.fail(f"business notice migration was rejected: {error}")

    def test_academic_migration_uses_db_owned_digest_trigger_and_required_constraints(self) -> None:
        sql = MIGRATION.read_text(encoding="utf-8")
        self.assertIn("noticepilot.academic_calendar_event_activation", sql)
        self.assertIn("noticepilot.academic_calendar_event_head", sql)
        self.assertNotIn("GENERATED ALWAYS AS", sql)
        self.assertIn("event_digest text NOT NULL", sql)
        self.assertIn("CREATE FUNCTION noticepilot.bind_academic_calendar_event_activation_digests", sql)
        self.assertIn("BEFORE INSERT", sql)
        self.assertIn("NEW.event_payload::text", sql)
        self.assertIn("UNIQUE (calendar_event_id, revision_id)", sql)
        self.assertIn("FOREIGN KEY (calendar_event_id, previous_revision_id)", sql)
        self.assertIn("FOREIGN KEY (calendar_event_id, active_revision_id)", sql)
        self.assertIn("DEFERRABLE INITIALLY DEFERRED", sql)
        self.assertIn("BEFORE UPDATE OR DELETE", sql)
        self.assertIn("academic activation history is immutable", sql)

    def test_live_source_observation_migration_is_additive_and_immutable(self) -> None:
        migration = ROOT / "migrations" / "postgresql" / "0006_academic_live_source_observation.sql"
        sql = migration.read_text(encoding="utf-8")
        self.assertIn("noticepilot.academic_live_source_capture", sql)
        self.assertIn("noticepilot.academic_live_source_capture_item", sql)
        self.assertIn("body_bytes bytea NOT NULL", sql)
        self.assertIn("body_length bigint NOT NULL", sql)
        self.assertIn("body_sha256 text NOT NULL", sql)
        self.assertIn("capture_manifest jsonb NOT NULL", sql)
        self.assertIn("UNIQUE (institution_id, board_id, capture_id)", sql)
        self.assertIn("UNIQUE (capture_row_id, pst_sn)", sql)
        self.assertIn("UNIQUE (capture_row_id, source_ordinal)", sql)
        self.assertIn("CREATE FUNCTION noticepilot.bind_academic_live_source_capture_body_digest", sql)
        self.assertIn("BEFORE INSERT", sql)
        self.assertIn("octet_length(NEW.body_bytes)", sql)
        self.assertIn("sha256(NEW.body_bytes)", sql)
        self.assertIn("academic live-source observation is immutable", sql)
        self.assertNotIn("ON DELETE CASCADE", sql)
        self.assertNotIn("CREATE EXTENSION", sql)
        self.assertNotIn("academic_calendar_event_activation", sql)
        self.assertNotIn("academic_source_event_binding", sql)
        self.assertNotIn("subscription_feed", sql)

    def test_parent_authority_migration_is_additive_strict_and_immutable(self) -> None:
        migration = ROOT / "migrations" / "postgresql" / "0007_academic_parent_authority_resolution.sql"
        sql = migration.read_text(encoding="utf-8")
        self.assertIn("noticepilot.academic_parent_document", sql)
        self.assertIn("noticepilot.academic_parent_schedule_row", sql)
        self.assertIn("noticepilot.academic_live_source_authority_binding", sql)
        self.assertIn("REFERENCES noticepilot.academic_live_source_capture_item", sql)
        self.assertIn(
            "UNIQUE (capture_item_id, parent_document_id, matching_policy_version, term_policy_version)",
            sql,
        )
        self.assertIn(
            "FOREIGN KEY (parent_document_id, academic_year)",
            sql,
        )
        self.assertIn(
            "REFERENCES noticepilot.academic_parent_document(parent_document_id, academic_year)",
            sql,
        )
        self.assertIn("operational_title text", sql)
        self.assertIn("operational_start date", sql)
        self.assertIn("operational_end date", sql)
        self.assertIn("academic parent authority is immutable", sql)
        self.assertIn("BEFORE UPDATE OR DELETE", sql)
        self.assertNotIn("ON DELETE CASCADE", sql)
        self.assertNotIn("CREATE EXTENSION", sql)
        self.assertNotIn("INSERT INTO noticepilot.academic_calendar_event_activation", sql)
        self.assertNotIn("INSERT INTO noticepilot.calendar_event", sql)
        self.assertNotIn("INSERT INTO noticepilot.subscription_feed", sql)

    def test_qrs_activation_link_migration_is_additive_immutable_and_qrs_only(self) -> None:
        migration = (
            ROOT / "migrations" / "postgresql"
            / "0008_academic_authority_activation_link.sql"
        )
        sql = migration.read_text(encoding="utf-8")
        for table in (
            "noticepilot.academic_authority_event_identity",
            "noticepilot.academic_authority_source_link",
            "noticepilot.academic_authority_activation_receipt",
        ):
            self.assertIn(table, sql)
        self.assertIn(
            "UNIQUE (institution_id, academic_year, parent_row_id, academic_scope_id)",
            sql,
        )
        self.assertIn(
            "FOREIGN KEY (binding_id, capture_item_id)",
            sql,
        )
        self.assertIn(
            "FOREIGN KEY (event_identity_key, calendar_event_id)",
            sql,
        )
        self.assertRegex(
            sql,
            r"FOREIGN KEY \(\s*source_link_id, binding_id, "
            r"event_identity_key, calendar_event_id\s*\)",
        )
        self.assertIn("receipt_payload = jsonb_build_object", sql)
        self.assertIn("academic authority activation provenance is immutable", sql)
        self.assertIn("BEFORE UPDATE OR DELETE", sql)
        self.assertNotIn("ON DELETE CASCADE", sql)
        self.assertNotIn("CREATE EXTENSION", sql)
        self.assertNotIn("INSERT INTO noticepilot.calendar_event", sql)
        self.assertNotIn("ALTER TABLE noticepilot.calendar_event", sql)

    def test_qrs_direct_feed_integration_migration_only_expands_preference_scope_values(self) -> None:
        migration = (
            ROOT / "migrations" / "postgresql"
            / "0009_academic_qrs_direct_feed_integration.sql"
        )
        sql = migration.read_text(encoding="utf-8")
        self.assertIn("ALTER TABLE noticepilot.academic_subscription_preference", sql)
        self.assertIn(
            "academic_subscription_preference_academic_scope_ids_check",
            sql,
        )
        self.assertIn('["gangneung_wonju"]', sql)
        self.assertIn(
            '["chuncheon_samcheok", "gangneung_wonju"]',
            sql,
        )
        self.assertNotIn("academic_source_event_binding", sql)
        self.assertNotIn("academic_calendar_event_activation", sql)
        self.assertNotIn("academic_authority_activation_receipt", sql)
        self.assertNotIn("CREATE TABLE", sql)
        self.assertNotIn("CREATE EXTENSION", sql)

    def test_qrs_direct_feed_integration_migration_meets_shared_loader_validation(self) -> None:
        migration = (
            ROOT / "migrations" / "postgresql"
            / "0009_academic_qrs_direct_feed_integration.sql"
        )
        validate_migration_sql(
            migration.read_text(encoding="utf-8"),
            migration_version="0009_academic_qrs_direct_feed_integration",
        )

    def test_published_notice_calendar_migration_is_additive_and_monotonic(self) -> None:
        sql = PUBLISHED_NOTICE_MIGRATION.read_text(encoding="utf-8")

        expected_tables = (
            "noticepilot.published_notice_calendar_entry",
            "noticepilot.published_notice_collection_checkpoint",
        )
        self.assertEqual(
            tuple(re.findall(r"CREATE TABLE ([a-z0-9_.]+) ", sql)),
            expected_tables,
        )
        for table in expected_tables:
            self.assertIn(f"CREATE TABLE {table}", sql)
        for column in (
            "schema_version",
            "institution_id",
            "board_id",
            "notice_id",
            "uid",
            "summary",
            "start_date",
            "source_url",
            "sequence",
            "first_observed_at",
            "last_observed_at",
            "last_changed_at",
        ):
            self.assertIn(column, sql)
        self.assertIn("PRIMARY KEY (institution_id, board_id, notice_id)", sql)
        self.assertIn("UNIQUE (uid)", sql)
        self.assertIn("notice_id ~ '^[0-9]+$'", sql)
        self.assertIn("board_id IN ('720', '721')", sql)
        self.assertIn("sequence >= 0", sql)
        self.assertIn("char_length(summary) BETWEEN 1 AND 500", sql)
        self.assertIn("jsonb_typeof(value) <> 'array'", sql)
        self.assertIn("valid_published_notice_frontier(frontier_notice_ids)", sql)
        self.assertIn("first_observed_at <= last_changed_at", sql)
        self.assertIn("last_changed_at <= last_observed_at", sql)
        self.assertIn("reject_published_notice_entry_mutation", sql)
        self.assertIn("reject_published_notice_checkpoint_mutation", sql)
        self.assertIn("BEFORE UPDATE OR DELETE", sql)
        self.assertIn("published notice entry deletion is forbidden", sql)
        self.assertIn("published notice checkpoint deletion is forbidden", sql)
        self.assertIn("published_notice_calendar_order_idx", sql)
        self.assertIn("published_notice_calendar_observed_idx", sql)
        self.assertNotIn("REFERENCES noticepilot.calendar_event", sql)
        self.assertNotIn("CREATE EXTENSION", sql)
        self.assertNotIn("raw_token", sql.lower())
        self.assertNotIn("INSERT INTO noticepilot.calendar_event", sql)
        self.assertNotIn("subscription_feed", sql)
        self.assertNotIn("ledger", sql.lower())

    def test_published_notice_calendar_migration_meets_shared_loader_validation(self) -> None:
        validate_migration_sql(
            PUBLISHED_NOTICE_MIGRATION.read_text(encoding="utf-8"),
            migration_version=PUBLISHED_NOTICE_MIGRATION_VERSION,
        )

    def test_published_notice_subscription_migration_is_additive_and_strict(self) -> None:
        self.assertTrue(PUBLISHED_NOTICE_SUBSCRIPTION_MIGRATION.is_file())
        sql = PUBLISHED_NOTICE_SUBSCRIPTION_MIGRATION.read_text(encoding="utf-8")

        self.assertEqual(
            tuple(re.findall(r"CREATE TABLE ([a-z0-9_.]+) ", sql)),
            ("noticepilot.published_notice_feed_registration",),
        )
        self.assertIn("UNIQUE (profile_id)", sql)
        self.assertIn("FOREIGN KEY (feed_id, profile_id)", sql)
        self.assertIn("REFERENCES noticepilot.subscription_feed(feed_id, profile_id)", sql)
        self.assertIn("noticepilot.publishedNoticeSubscriptionProfile.v0.1", sql)
        self.assertIn("reject_published_notice_profile_revision_mutation", sql)
        self.assertIn("validate_published_notice_feed_registration", sql)
        self.assertIn("enforce_published_notice_feed_shape", sql)
        self.assertIn("BEFORE UPDATE OR DELETE", sql)
        self.assertNotIn("CREATE EXTENSION", sql)
        self.assertNotIn("raw_token", sql.lower())
        self.assertNotIn("ADD COLUMN token_prefix", sql)
        self.assertNotIn("INSERT INTO noticepilot.calendar_event", sql)

    def test_published_notice_subscription_migration_meets_shared_loader_validation(self) -> None:
        self.assertTrue(PUBLISHED_NOTICE_SUBSCRIPTION_MIGRATION.is_file())
        validate_migration_sql(
            PUBLISHED_NOTICE_SUBSCRIPTION_MIGRATION.read_text(encoding="utf-8"),
            migration_version=PUBLISHED_NOTICE_SUBSCRIPTION_MIGRATION_VERSION,
        )

    def test_published_notice_campus_migration_is_additive_strict_and_rollback_compatible(self) -> None:
        self.assertTrue(PUBLISHED_NOTICE_CAMPUS_MIGRATION.is_file())
        sql = PUBLISHED_NOTICE_CAMPUS_MIGRATION.read_text(encoding="utf-8")

        self.assertEqual(
            tuple(re.findall(r"CREATE TABLE ([a-z0-9_.]+) ", sql)),
            ("noticepilot.published_notice_feed_campus_preference",),
        )
        for column in (
            "campus_schema_version",
            "campus_scope",
            "campus_ids",
            "campus_source_label",
        ):
            self.assertIn(f"ADD COLUMN {column}", sql)
        self.assertIn("valid_published_notice_campus_companion", sql)
        self.assertIn("noticepilot.publishedNoticeCampusCompanion.v0.1", sql)
        self.assertIn("noticepilot.publishedNoticeCampusPreference.v0.1", sql)
        self.assertIn("published_notice_feed_campus_preference", sql)
        self.assertIn("REFERENCES noticepilot.published_notice_feed_registration", sql)
        self.assertIn("BEFORE UPDATE OR DELETE", sql)
        self.assertIn("published notice campus preference is immutable", sql)
        self.assertIn("sequence <> OLD.sequence + 1", sql)
        self.assertNotIn("DROP COLUMN", sql)
        self.assertNotIn("CREATE EXTENSION", sql)
        self.assertNotIn("raw_token", sql.lower())

    def test_published_notice_campus_migration_meets_shared_loader_validation(self) -> None:
        self.assertTrue(PUBLISHED_NOTICE_CAMPUS_MIGRATION.is_file())
        validate_migration_sql(
            PUBLISHED_NOTICE_CAMPUS_MIGRATION.read_text(encoding="utf-8"),
            migration_version=PUBLISHED_NOTICE_CAMPUS_MIGRATION_VERSION,
        )


@unittest.skipUnless(postgres_test_enabled(), "requires NOTICEPILOT_TEST_POSTGRES=true")
class AcademicPostgresMigrationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import os
        import psycopg

        cls.connection = psycopg.connect(os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"])
        require_postgres_17_test_database(cls.connection)
        execute_migrations(cls.connection, ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        # PostgreSQL requires every FK-related table in the same TRUNCATE
        # statement even when the dependent is already empty.
        with self.connection.cursor() as cursor:
            cursor.execute(
                "TRUNCATE noticepilot.academic_authority_activation_receipt, "
                "noticepilot.academic_calendar_event_head, "
                "noticepilot.academic_calendar_event_activation"
            )
        self.connection.commit()

    def test_second_apply_is_noop_and_records_existing_singular_ledger(self) -> None:
        checksums = execute_migrations(self.connection, ROOT)
        self.assertEqual(checksums[ACADEMIC_MIGRATION_VERSION], file_sha256(MIGRATION))
        self.assertEqual(
            checksums[QRS_DIRECT_FEED_MIGRATION_VERSION],
            file_sha256(QRS_DIRECT_FEED_MIGRATION),
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT checksum_sha256 FROM noticepilot.schema_migration WHERE version = %s",
                (ACADEMIC_MIGRATION_VERSION,),
            )
            row = cursor.fetchone()
        self.assertEqual(str(row[0]).strip(), file_sha256(MIGRATION))
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT checksum_sha256 FROM noticepilot.schema_migration WHERE version = %s",
                (QRS_DIRECT_FEED_MIGRATION_VERSION,),
            )
            row = cursor.fetchone()
        self.assertEqual(str(row[0]).strip(), file_sha256(QRS_DIRECT_FEED_MIGRATION))

    def test_checksum_mismatch_fails_closed_without_mutating_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            copied_root = Path(temporary)
            copied_directory = copied_root / "migrations" / "postgresql"
            copied_directory.mkdir(parents=True)
            copied = copied_directory / MIGRATION.name
            shutil.copyfile(MIGRATION, copied)
            copied.write_text(
                copied.read_text(encoding="utf-8").replace(
                    "\nCOMMIT;\n",
                    "\n-- altered\nCOMMIT;\n",
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PostgresPersistenceError):
                execute_migration(self.connection, copied)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT checksum_sha256 FROM noticepilot.schema_migration WHERE version = %s",
                (ACADEMIC_MIGRATION_VERSION,),
            )
            row = cursor.fetchone()
        self.assertEqual(str(row[0]).strip(), file_sha256(MIGRATION))

    def test_catalog_exposes_composite_fk_digest_triggers_and_index(self) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT conname, contype, condeferrable
                FROM pg_constraint
                WHERE conrelid IN (
                  'noticepilot.academic_calendar_event_activation'::regclass,
                  'noticepilot.academic_calendar_event_head'::regclass
                )
                """
            )
            constraints = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
            cursor.execute(
                """
                SELECT column_name, is_generated
                FROM information_schema.columns
                WHERE table_schema = 'noticepilot'
                  AND table_name = 'academic_calendar_event_activation'
                  AND column_name IN ('event_digest', 'revision_digest', 'authority_digest')
                """
            )
            generated = dict(cursor.fetchall())
            cursor.execute(
                """
                SELECT tgname,
                       (tgtype & 2) <> 0 AS before,
                       (tgtype & 1) <> 0 AS row_level,
                       tgenabled
                FROM pg_trigger
                WHERE tgrelid = 'noticepilot.academic_calendar_event_activation'::regclass
                  AND NOT tgisinternal
                """
            )
            triggers = {row[0]: row[1:] for row in cursor.fetchall()}
            cursor.execute(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE schemaname = 'noticepilot'
                  AND tablename = 'academic_calendar_event_activation'
                """
            )
            indexes = {row[0] for row in cursor.fetchall()}
        self.assertEqual(
            constraints["academic_calendar_event_activation_event_revision_unique"],
            ("u", False),
        )
        self.assertEqual(
            constraints["academic_calendar_event_activation_previous_revision_fk"],
            ("f", True),
        )
        self.assertEqual(
            constraints["academic_calendar_event_head_activation_fk"],
            ("f", True),
        )
        self.assertEqual(generated, {
            "event_digest": "NEVER",
            "revision_digest": "NEVER",
            "authority_digest": "NEVER",
        })
        self.assertEqual(
            triggers["academic_calendar_event_activation_bind_digests"],
            (True, True, "O"),
        )
        self.assertEqual(
            triggers["reject_academic_calendar_event_activation_update_delete"],
            (True, True, "O"),
        )
        self.assertIn("academic_calendar_event_activation_history_idx", indexes)
