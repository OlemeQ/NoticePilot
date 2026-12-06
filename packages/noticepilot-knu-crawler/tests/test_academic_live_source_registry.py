from __future__ import annotations

import json
import copy
import unittest
from pathlib import Path

from noticepilot_academic_live_source_registry import (
    AcademicLiveSourceRegistryValidationError,
    load_academic_live_source_registry,
)


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "configs" / "academic_live_source_registry.v0.1.json"
GENERAL_REGISTRY = ROOT / "configs" / "knu_board_registry.v0.2.json"


class AcademicLiveSourceRegistryTests(unittest.TestCase):
    def test_loads_exact_academic_source_registry(self) -> None:
        registry = load_academic_live_source_registry(REGISTRY)
        self.assertEqual(registry["schemaVersion"], "noticepilot.academicLiveSourceRegistry.v0.1")
        self.assertEqual(registry["institutionId"], "kangwon.ac.kr")
        self.assertEqual(
            registry["sources"],
            [
                {
                    "boardId": "714",
                    "academicScopeId": "chuncheon_samcheok",
                    "listUrl": "https://www.kangwon.ac.kr/ko/bbs/714/list.do",
                },
                {
                    "boardId": "873",
                    "academicScopeId": "gangneung_wonju",
                    "listUrl": "https://www.kangwon.ac.kr/ko/bbs/873/list.do",
                },
            ],
        )

    def test_rejects_non_official_or_general_notice_shape(self) -> None:
        invalid = {
            "schemaVersion": "noticepilot.academicLiveSourceRegistry.v0.1",
            "institutionId": "kangwon.ac.kr",
            "sources": [{"boardId": "714", "academicScopeId": "chuncheon_samcheok", "listUrl": "http://example.test"}],
        }
        with self.assertRaises(AcademicLiveSourceRegistryValidationError):
            load_academic_live_source_registry(invalid)

    def test_general_board_registry_remains_separate(self) -> None:
        general = json.loads(GENERAL_REGISTRY.read_text(encoding="utf-8"))
        board_ids = {row["boardId"] for row in general}
        self.assertTrue({"714", "873"}.isdisjoint(board_ids))

    def test_rejects_malformed_board_id_with_domain_error(self) -> None:
        invalid = copy.deepcopy(load_academic_live_source_registry(REGISTRY))
        invalid["sources"][0]["boardId"] = ["714"]
        with self.assertRaises(AcademicLiveSourceRegistryValidationError):
            load_academic_live_source_registry(invalid)


if __name__ == "__main__":
    unittest.main()
