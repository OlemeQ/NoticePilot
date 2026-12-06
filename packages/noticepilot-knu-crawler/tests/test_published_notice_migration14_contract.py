from __future__ import annotations

import re
import unittest
from pathlib import Path

from noticepilot_postgres_persistence import discover_migrations, file_sha256
from noticepilot_published_notice_personal_config import (
    load_published_notice_personal_calendar_config,
)


ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations/postgresql"
MIGRATION_13 = MIGRATIONS / "0013_published_notice_six_board_expansion.sql"
MIGRATION_14 = MIGRATIONS / "0014_business_notice_source.sql"


class PublishedNoticeMigration14ContractTests(unittest.TestCase):
    def test_migration_14_exists_last_and_preserves_migration_13(self) -> None:
        self.assertTrue(MIGRATION_14.is_file(), "migration 14 is missing")
        self.assertEqual(discover_migrations(MIGRATIONS)[-1].name, MIGRATION_14.name)
        self.assertEqual(
            file_sha256(MIGRATION_13),
            "8359202284ac784780f197562a5ad5433ddfe36f6327f3115efa03347ab7b629",
        )

    def test_migration_14_matches_seven_source_config_and_exact_business_url(self) -> None:
        sql = MIGRATION_14.read_text(encoding="utf-8")
        config = load_published_notice_personal_calendar_config(
            ROOT / "configs/published_notice_personal_calendar.v0.2.json",
            ROOT / "configs/knu_board_registry.v0.2.json",
        )
        board_checks = re.findall(r"CHECK \(board_id IN \(([^)]+)\)\)", sql)
        self.assertEqual(len(board_checks), 2)
        for check in board_checks:
            self.assertEqual(
                tuple(re.findall(r"'([^']+)'", check)),
                config.canonical_board_ids,
            )
        for fragment in (
            "DROP CONSTRAINT published_notice_calendar_entry_source_url",
            "board_id = 'biz-community-notice'",
            "https://biz.kangwon.ac.kr/biz/community/notice.do?mode=view&articleNo=",
            "&article.offset=0&articleLimit=10",
        ):
            self.assertIn(fragment, sql)
        self.assertNotIn("CREATE EXTENSION", sql)
        self.assertRegex(sql, r"(?s)^BEGIN;.*COMMIT;\s*$")


if __name__ == "__main__":
    unittest.main()
