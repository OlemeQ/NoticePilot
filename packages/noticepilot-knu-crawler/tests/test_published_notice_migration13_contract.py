from __future__ import annotations

import re
import unittest
from pathlib import Path

from noticepilot_postgres_persistence import discover_migrations, file_sha256
ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations/postgresql"
MIGRATION = MIGRATIONS / "0013_published_notice_six_board_expansion.sql"


class PublishedNoticeMigration13ContractTests(unittest.TestCase):
    def test_migration_13_exists_before_14_and_preserves_migration_10_12_checksums(self) -> None:
        self.assertTrue(MIGRATION.is_file(), "migration 13 is missing")
        self.assertEqual(discover_migrations(MIGRATIONS)[-2].name, MIGRATION.name)
        self.assertEqual(
            file_sha256(MIGRATIONS / "0010_published_notice_calendar.sql"),
            "f9cbcc427a40d04ecd5aa93f99f289fe5dfc53c996118dc21b2b46ea643e1bf3",
        )
        self.assertEqual(
            file_sha256(MIGRATIONS / "0012_published_notice_campus_companion.sql"),
            "6a9cbf25241d2c60a8b0d9df54a5dd748010cff22ba72102faf82b40b2f369af",
        )

    def test_sql_matches_configured_boards_frontier_and_revision_invariants(self) -> None:
        self.assertTrue(MIGRATION.is_file(), "migration 13 is missing")
        sql = MIGRATION.read_text(encoding="utf-8")
        migration_13_board_ids = ("504", "715", "717", "719", "720", "721")
        board_checks = re.findall(
            r"CHECK \(board_id IN \(([^)]+)\)\)",
            sql,
        )
        self.assertEqual(len(board_checks), 2)
        for check in board_checks:
            self.assertEqual(
                tuple(re.findall(r"'([0-9]+)'", check)),
                migration_13_board_ids,
            )
        for fragment in (
            "CREATE OR REPLACE FUNCTION noticepilot.valid_published_notice_frontier",
            "jsonb_array_length(value) <> 3",
            "published_notice_feed_campus_preference_revision",
            "published_notice_feed_campus_preference_head",
            "PRIMARY KEY (feed_id, preference_revision)",
            "FOREIGN KEY (feed_id, current_revision)",
            "noticepilot.publishedNoticeCampusPreferenceRevision.v0.1",
            "pg_catalog.sha256",
            "BEFORE INSERT",
            "BEFORE UPDATE OR DELETE",
            "preference revision is immutable",
            "preference head update is not monotonic",
            "INSERT INTO noticepilot.published_notice_feed_campus_preference_revision",
            "FROM noticepilot.published_notice_feed_campus_preference",
        ):
            self.assertIn(fragment, sql)
        self.assertNotIn("CREATE EXTENSION", sql)
        self.assertRegex(
            sql,
            r"(?s)^BEGIN;.*COMMIT;\s*$",
        )


if __name__ == "__main__":
    unittest.main()
