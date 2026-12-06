from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from dataclasses import fields
from hashlib import sha256
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "server/python"))

try:
    from knu_published_notice_personal_config import (
        PublishedNoticePersonalCalendarConfigError,
        canonical_config_bytes,
        load_published_notice_personal_calendar_config,
    )
except ModuleNotFoundError:
    PublishedNoticePersonalCalendarConfigError = None
    canonical_config_bytes = None
    load_published_notice_personal_calendar_config = None


CONFIG_PATH = (
    ROOT
    / "packages/noticepilot-knu-crawler/configs"
    / "published_notice_personal_calendar.v0.2.json"
)
REGISTRY_PATH = (
    ROOT
    / "packages/noticepilot-knu-crawler/configs"
    / "knu_board_registry.v0.2.json"
)
EXPECTED_CONFIG_SHA256 = (
    "c11703b9348c1614bd437a80f2c0c2dcbac6f13add794f26e16c7d2d92122325"
)


def _load_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _v02_candidate() -> dict[str, object]:
    candidate = copy.deepcopy(_load_json(CONFIG_PATH))
    assert isinstance(candidate, dict)
    return candidate


@unittest.skipIf(
    load_published_notice_personal_calendar_config is None,
    "published-notice personal config loader is not implemented",
)
class PublishedNoticePersonalCalendarConfigTests(unittest.TestCase):
    def test_loads_v02_without_obsolete_bootstrap_config_vocabulary(self) -> None:
        candidate = _v02_candidate()
        registry = _load_json(REGISTRY_PATH)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.json"
            registry_path = root / "registry.json"
            config_path.write_text(
                json.dumps(candidate, ensure_ascii=False),
                encoding="utf-8",
            )
            registry_path.write_text(
                json.dumps(registry, ensure_ascii=False),
                encoding="utf-8",
            )

            config = load_published_notice_personal_calendar_config(
                config_path,
                registry_path,
            )

            self.assertEqual(
                config.schema_version,
                "noticepilot.publishedNoticePersonalCalendarConfig.v0.2",
            )
            self.assertEqual(
                config.canonical_board_ids,
                (
                    "504",
                    "715",
                    "717",
                    "719",
                    "720",
                    "721",
                    "biz-community-notice",
                ),
            )
            self.assertEqual(
                tuple(field.name for field in fields(config.boards[0])),
                ("board_id", "display_label"),
            )
            self.assertFalse(hasattr(config, "bootstrap_board_ids"))
            self.assertFalse(hasattr(config.collection, "bootstrap"))
            self.assertEqual(config.refresh_board_ids, config.canonical_board_ids)

    def test_loads_exact_product_policy_and_canonical_bytes(self) -> None:
        source_before = CONFIG_PATH.read_bytes()

        config = load_published_notice_personal_calendar_config(
            CONFIG_PATH,
            REGISTRY_PATH,
        )

        self.assertEqual(
            config.canonical_board_ids,
            ("504", "715", "717", "719", "720", "721", "biz-community-notice"),
        )
        self.assertFalse(hasattr(config, "bootstrap_board_ids"))
        self.assertEqual(config.refresh_board_ids, config.canonical_board_ids)
        self.assertEqual(
            config.canonical_board_ordinal,
            {
                "504": 0,
                "715": 1,
                "717": 2,
                "719": 3,
                "720": 4,
                "721": 5,
                "biz-community-notice": 6,
            },
        )
        self.assertEqual(config.excluded_canonical_board_ids, ("716", "722", "723"))
        self.assertEqual(config.rejected_alias_board_ids, ("718", "750"))
        self.assertEqual(config.calendar_name, "NoticePilot Example Calendar")
        self.assertEqual(config.timezone, "Asia/Seoul")
        self.assertEqual(config.selected_campuses, ("chuncheon", "samcheok", "dogye", "gangneung_wonju"))
        self.assertTrue(config.include_all)
        self.assertFalse(config.include_unknown)
        self.assertEqual(
            config.leading_source_labels,
            ("[일반공지]", "[행사안내]", "[장학공지]"),
        )
        self.assertEqual(
            config.deduplication_precedence,
            (("715", "504"), ("721", "504")),
        )
        self.assertEqual(config.collection.page_size, 10)
        self.assertEqual(config.collection.frontier_window_size, 3)
        self.assertEqual(config.collection.maximum_unique_notices, 60)
        self.assertTrue(
            hasattr(config.collection, "maximum_pinned_notices"),
            "collection config must expose the pinned-notice safety bound",
        )
        self.assertEqual(config.collection.maximum_pinned_notices, 128)
        self.assertEqual(config.collection.maximum_physical_requests_per_board, 8)
        self.assertFalse(hasattr(config.collection, "bootstrap"))
        self.assertEqual(config.collection.refresh.maximum_pages, 2)
        self.assertEqual(config.collection.refresh.maximum_run_physical_requests, 56)
        self.assertEqual(config.collection.refresh.deadline_seconds, 240)
        encoded = canonical_config_bytes(config)
        self.assertEqual(len(encoded), 1267)
        self.assertEqual(sha256(encoded).hexdigest(), EXPECTED_CONFIG_SHA256)
        self.assertEqual(config.canonical_sha256, EXPECTED_CONFIG_SHA256)
        self.assertEqual(CONFIG_PATH.read_bytes(), source_before)

    def test_rejects_malformed_cross_field_config_without_mutating_inputs(self) -> None:
        valid = _load_json(CONFIG_PATH)
        registry = _load_json(REGISTRY_PATH)
        self.assertIsInstance(valid, dict)
        self.assertIsInstance(registry, list)
        cases: dict[str, object] = {}

        extra_key = copy.deepcopy(valid)
        extra_key["unexpected"] = True
        cases["extra key"] = extra_key

        alias_as_board = copy.deepcopy(valid)
        alias_as_board["boards"][0]["boardId"] = "718"
        cases["alias as canonical board"] = alias_as_board

        obsolete_board_key = copy.deepcopy(valid)
        obsolete_board_key["boards"][0]["bootstrap"] = True
        cases["obsolete board bootstrap key"] = obsolete_board_key

        obsolete_collection_key = copy.deepcopy(valid)
        obsolete_collection_key["collection"]["bootstrap"] = {
            "maximumPages": 6,
            "maximumRunPhysicalRequests": 32,
        }
        cases["obsolete collection bootstrap key"] = obsolete_collection_key

        cyclic_precedence = copy.deepcopy(valid)
        cyclic_precedence["deduplication"]["precedence"].append(
            {"preferredBoardId": "504", "suppressedBoardId": "715"}
        )
        cases["cyclic precedence"] = cyclic_precedence

        decomposed_label = copy.deepcopy(valid)
        decomposed_label["boards"][0]["displayLabel"] = "\u1100\u1161"
        cases["non-NFC label"] = decomposed_label

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry_path = root / "registry.json"
            registry_path.write_text(
                json.dumps(registry, ensure_ascii=False),
                encoding="utf-8",
            )
            for label, candidate in cases.items():
                with self.subTest(label=label):
                    candidate_before = copy.deepcopy(candidate)
                    config_path = root / "config.json"
                    config_path.write_text(
                        json.dumps(candidate, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    with self.assertRaises(
                        PublishedNoticePersonalCalendarConfigError
                    ) as raised:
                        load_published_notice_personal_calendar_config(
                            config_path,
                            registry_path,
                        )
                    self.assertEqual(raised.exception.code, "config_invalid")
                    self.assertEqual(candidate, candidate_before)

    def test_rejects_symlinked_config_and_registry_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_link = root / "config.json"
            registry_link = root / "registry.json"
            config_link.symlink_to(CONFIG_PATH)
            registry_link.symlink_to(REGISTRY_PATH)

            for config_path, registry_path in (
                (config_link, REGISTRY_PATH),
                (CONFIG_PATH, registry_link),
            ):
                with self.subTest(path=config_path if config_path.is_symlink() else registry_path):
                    with self.assertRaises(
                        PublishedNoticePersonalCalendarConfigError
                    ) as raised:
                        load_published_notice_personal_calendar_config(
                            config_path,
                            registry_path,
                        )
                    self.assertEqual(raised.exception.code, "config_invalid")


class PublishedNoticePersonalCalendarConfigRedTest(unittest.TestCase):
    def test_loader_module_exists(self) -> None:
        self.assertIsNotNone(
            load_published_notice_personal_calendar_config,
            "knu_published_notice_personal_config is missing",
        )


if __name__ == "__main__":
    unittest.main()
