from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path


try:
    from noticepilot_published_notice_personal_config import (
        PublishedNoticePersonalCalendarConfigError,
        canonical_published_notice_board_ids,
        canonical_config_bytes,
        load_published_notice_personal_calendar_config,
    )
except ModuleNotFoundError:
    PublishedNoticePersonalCalendarConfigError = None
    canonical_published_notice_board_ids = None
    canonical_config_bytes = None
    load_published_notice_personal_calendar_config = None


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "configs/published_notice_personal_calendar.v0.2.json"
REGISTRY_PATH = ROOT / "configs/knu_board_registry.v0.2.json"
CONFORMANCE_MANIFEST_PATH = (
    ROOT
    / "tests/fixtures/published_notice_personal_config_conformance/manifest.json"
)


def _load_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _mutated(value: object, mutations: list[dict[str, object]]) -> object:
    result = copy.deepcopy(value)
    for mutation in mutations:
        operation = mutation["operation"]
        if operation == "removeBoardField":
            matches = [
                row
                for row in result
                if isinstance(row, dict) and row.get("boardId") == mutation["boardId"]
            ]
            assert len(matches) == 1
            del matches[0][mutation["field"]]
            continue
        path = mutation["path"]
        assert isinstance(path, list) and path
        parent = result
        for segment in path[:-1]:
            parent = parent[segment]
        key = path[-1]
        if operation in {"add", "replace"}:
            parent[key] = copy.deepcopy(mutation["value"])
        elif operation == "remove":
            del parent[key]
        elif operation == "append":
            parent[key].append(copy.deepcopy(mutation["value"]))
        else:
            raise AssertionError(f"unsupported conformance mutation: {operation}")
    return result


class PublishedNoticePersonalConfigPackageBoundaryTests(unittest.TestCase):
    def test_package_owns_the_shared_python_loader(self) -> None:
        self.assertIsNotNone(
            load_published_notice_personal_calendar_config,
            "package-level published-notice config loader is missing",
        )

    @unittest.skipIf(
        load_published_notice_personal_calendar_config is None,
        "package-level loader is not implemented",
    )
    def test_package_loader_returns_the_reviewed_canonical_digest(self) -> None:
        config = load_published_notice_personal_calendar_config(
            CONFIG_PATH,
            REGISTRY_PATH,
        )

        self.assertEqual(
            config.canonical_sha256,
            "c11703b9348c1614bd437a80f2c0c2dcbac6f13add794f26e16c7d2d92122325",
        )
        self.assertEqual(len(canonical_config_bytes(config)), 1267)

    @unittest.skipIf(
        load_published_notice_personal_calendar_config is None,
        "package-level loader is not implemented",
    )
    def test_shared_semantic_conformance_vectors(self) -> None:
        manifest = _load_json(CONFORMANCE_MANIFEST_PATH)
        self.assertEqual(
            manifest["schemaVersion"],
            "noticepilot.publishedNoticePersonalCalendarConfigConformance.v0.1",
        )
        base_config = _load_json(CONFIG_PATH)
        base_registry = _load_json(REGISTRY_PATH)

        with tempfile.TemporaryDirectory() as directory:
            temporary = Path(directory)
            for vector in manifest["vectors"]:
                with self.subTest(vector=vector["id"]):
                    config_path = temporary / f"{vector['id']}-config.json"
                    registry_path = temporary / f"{vector['id']}-registry.json"
                    config_path.write_text(
                        json.dumps(
                            _mutated(base_config, vector["configMutations"]),
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    registry_path.write_text(
                        json.dumps(
                            _mutated(base_registry, vector["registryMutations"]),
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )

                    if vector["expected"]["accept"]:
                        config = load_published_notice_personal_calendar_config(
                            config_path,
                            registry_path,
                        )
                        encoded = canonical_config_bytes(config)
                        self.assertEqual(
                            len(encoded),
                            vector["expected"]["canonicalByteLength"],
                        )
                        self.assertEqual(
                            config.canonical_sha256,
                            vector["expected"]["canonicalSha256"],
                        )
                    else:
                        with self.assertRaises(
                            PublishedNoticePersonalCalendarConfigError
                        ) as raised:
                            load_published_notice_personal_calendar_config(
                                config_path,
                                registry_path,
                            )
                        self.assertEqual(
                            raised.exception.code,
                            vector["expected"]["errorCode"],
                        )

    @unittest.skipIf(
        load_published_notice_personal_calendar_config is None,
        "package-level loader is not implemented",
    )
    def test_shared_board_selection_conformance_vectors(self) -> None:
        manifest = _load_json(CONFORMANCE_MANIFEST_PATH)
        config = load_published_notice_personal_calendar_config(
            CONFIG_PATH,
            REGISTRY_PATH,
        )

        for vector in manifest["boardSelectionVectors"]:
            with self.subTest(vector=vector["id"]):
                if vector["expected"]["accept"]:
                    self.assertEqual(
                        canonical_published_notice_board_ids(
                            vector["boardIds"],
                            config,
                        ),
                        tuple(vector["boardIds"]),
                    )
                else:
                    with self.assertRaises(
                        PublishedNoticePersonalCalendarConfigError
                    ) as raised:
                        canonical_published_notice_board_ids(
                            vector["boardIds"],
                            config,
                        )
                    self.assertEqual(raised.exception.code, "config_invalid")


if __name__ == "__main__":
    unittest.main()
