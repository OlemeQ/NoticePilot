from __future__ import annotations

import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from knu_incremental_contracts import (  # noqa: E402
    CHECKPOINT_V2_SCHEMA,
    IncrementalCollectionError,
    ListItem,
    load_incremental_checkpoint,
    load_incremental_registry,
    metadata_fingerprint,
    observation_hash,
)


VALID_REGISTRY = {
    "schemaVersion": "noticepilot.routeS.sourceRegistry.v2",
    "institutionId": "kangwon.ac.kr",
    "sources": [
        {
            "sourceId": "knu-school-notice",
            "boardId": "720",
            "mode": "incremental",
            "completeListSnapshot": False,
            "pageSize": 10,
            "maximumPages": 10,
            "maximumNotices": 100,
            "maximumSourceHttpRequests": 150,
            "frontierWindowSize": 5,
        },
        {
            "sourceId": "knu-scholarship",
            "boardId": "721",
            "mode": "incremental",
            "completeListSnapshot": False,
            "pageSize": 10,
            "maximumPages": 10,
            "maximumNotices": 100,
            "maximumSourceHttpRequests": 150,
            "frontierWindowSize": 5,
        },
    ],
    "maximumRunHttpRequests": 300,
}


def load_foundation() -> object:
    root = Path(__file__).resolve().parents[3]
    path = root / "packages/noticepilot-knu-crawler/knu_crawler_probe.py"
    specification = importlib.util.spec_from_file_location(
        "test_knu_incremental_contracts_foundation",
        path,
    )
    if specification is None or specification.loader is None:
        raise RuntimeError("foundation unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


def valid_state(board_id: str) -> dict[str, object]:
    digest = "a" * 64
    successful_pst_sns = ("2518", "2517", "2516", "2510")
    return {
        "boardId": board_id,
        "bootstrapCompleted": True,
        "coverageStartPstSn": "2510",
        "frontierPstSns": ["2518", "2517", "2516"],
        "pendingPstSns": [],
        "sourceNoticeContentHashes": {
            pst_sn: digest for pst_sn in successful_pst_sns
        },
        "sourceNoticeObservationHashes": {
            pst_sn: digest for pst_sn in successful_pst_sns
        },
        "sourceNoticeMetadataFingerprints": {
            pst_sn: digest for pst_sn in successful_pst_sns
        },
        "lastCleanBatchId": f"batch-{digest}",
        "lastSuccessfulBatchId": f"batch-{digest}",
        "lastScanCompletedAt": "2026-07-29T00:00:00+00:00",
        "lastScanPageCount": 2,
    }


class IncrementalRegistryContractTests(unittest.TestCase):
    def test_loads_only_authorized_incremental_sources(self) -> None:
        registry = load_incremental_registry(VALID_REGISTRY)

        self.assertEqual(tuple(item.board_id for item in registry.sources), ("720", "721"))
        self.assertEqual(registry.maximum_run_http_requests, 300)

    def test_loads_all_configured_boards_in_canonical_order(self) -> None:
        value = copy.deepcopy(VALID_REGISTRY)
        template = value["sources"][0]
        value["sources"] = [
            {
                **template,
                "sourceId": f"knu-published-{board_id}",
                "boardId": board_id,
                "maximumSourceHttpRequests": 8,
            }
            for board_id in ("504", "715", "717", "719", "720", "721")
        ]
        value["maximumRunHttpRequests"] = 48

        try:
            registry = load_incremental_registry(value)
        except IncrementalCollectionError as error:
            self.fail(f"configured six-board registry was rejected: {error.code}")

        self.assertEqual(
            tuple(item.board_id for item in registry.sources),
            ("504", "715", "717", "719", "720", "721"),
        )

    def test_rejects_invalid_registry_contract_values(self) -> None:
        cases = []
        unknown_key = copy.deepcopy(VALID_REGISTRY)
        unknown_key["sources"][0]["selector"] = "#notice"
        cases.append(unknown_key)
        board_716 = copy.deepcopy(VALID_REGISTRY)
        board_716["sources"][0]["boardId"] = "716"
        cases.append(board_716)
        duplicate_source = copy.deepcopy(VALID_REGISTRY)
        duplicate_source["sources"][1]["sourceId"] = "knu-school-notice"
        cases.append(duplicate_source)
        duplicate_board = copy.deepcopy(VALID_REGISTRY)
        duplicate_board["sources"][1]["boardId"] = "720"
        cases.append(duplicate_board)
        sampled_mode = copy.deepcopy(VALID_REGISTRY)
        sampled_mode["sources"][0]["mode"] = "sampled"
        cases.append(sampled_mode)
        complete_snapshot = copy.deepcopy(VALID_REGISTRY)
        complete_snapshot["sources"][0]["completeListSnapshot"] = True
        cases.append(complete_snapshot)
        short_frontier = copy.deepcopy(VALID_REGISTRY)
        short_frontier["sources"][0]["frontierWindowSize"] = 2
        cases.append(short_frontier)
        boolean_limit = copy.deepcopy(VALID_REGISTRY)
        boolean_limit["sources"][0]["pageSize"] = True
        cases.append(boolean_limit)
        run_budget_too_small = copy.deepcopy(VALID_REGISTRY)
        run_budget_too_small["maximumRunHttpRequests"] = 149
        cases.append(run_budget_too_small)
        run_budget_too_large = copy.deepcopy(VALID_REGISTRY)
        run_budget_too_large["maximumRunHttpRequests"] = 301
        cases.append(run_budget_too_large)

        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(IncrementalCollectionError):
                    load_incremental_registry(value)

    def test_rejects_nonprivate_symlinked_and_repository_local_registry_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            private_path = root / "registry.json"
            private_path.write_text(json.dumps(VALID_REGISTRY), encoding="utf-8")
            private_path.chmod(0o600)
            self.assertEqual(load_incremental_registry(private_path).sources[0].board_id, "720")

            private_path.chmod(0o644)
            with self.assertRaises(IncrementalCollectionError):
                load_incremental_registry(private_path)
            private_path.chmod(0o600)

            link = root / "registry-link.json"
            link.symlink_to(private_path)
            with self.assertRaises(IncrementalCollectionError):
                load_incremental_registry(link)

        repository_root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory(dir=repository_root) as temporary:
            local_path = Path(temporary) / "registry.json"
            local_path.write_text(json.dumps(VALID_REGISTRY), encoding="utf-8")
            local_path.chmod(0o600)
            with self.assertRaises(IncrementalCollectionError):
                load_incremental_registry(local_path)


class IncrementalCheckpointContractTests(unittest.TestCase):
    def test_loads_valid_v2_checkpoint_and_rejects_malformed_state(self) -> None:
        value = {
            "schemaVersion": CHECKPOINT_V2_SCHEMA,
            "institutionId": "kangwon.ac.kr",
            "sources": {"knu-school-notice": valid_state("720")},
        }
        checkpoint = load_incremental_checkpoint(value, {"knu-school-notice": "720"})
        self.assertTrue(checkpoint.sources["knu-school-notice"].bootstrap_completed)

        malformed = copy.deepcopy(value)
        malformed["sources"]["knu-school-notice"]["frontierPstSns"] = []
        with self.assertRaises(IncrementalCollectionError):
            load_incremental_checkpoint(malformed, {"knu-school-notice": "720"})

    def test_rejects_strict_checkpoint_contract_boundary_violations(self) -> None:
        value = {
            "schemaVersion": CHECKPOINT_V2_SCHEMA,
            "institutionId": "kangwon.ac.kr",
            "sources": {"knu-school-notice": valid_state("720")},
        }
        cases: list[dict[str, object]] = []

        unknown_key = copy.deepcopy(value)
        unknown_key["sources"]["knu-school-notice"]["extra"] = "unexpected"
        cases.append(unknown_key)
        unknown_source = copy.deepcopy(value)
        unknown_source["sources"] = {"not-authorized": valid_state("720")}
        cases.append(unknown_source)
        mismatched_board = copy.deepcopy(value)
        mismatched_board["sources"]["knu-school-notice"]["boardId"] = "721"
        cases.append(mismatched_board)
        boolean_page_count = copy.deepcopy(value)
        boolean_page_count["sources"]["knu-school-notice"]["lastScanPageCount"] = True
        cases.append(boolean_page_count)
        uppercase_digest = copy.deepcopy(value)
        uppercase_digest["sources"]["knu-school-notice"]["sourceNoticeContentHashes"]["2518"] = "A" * 64
        cases.append(uppercase_digest)
        invalid_batch_id = copy.deepcopy(value)
        invalid_batch_id["sources"]["knu-school-notice"]["lastCleanBatchId"] = "batch-not-a-digest"
        cases.append(invalid_batch_id)
        invalid_timestamp = copy.deepcopy(value)
        invalid_timestamp["sources"]["knu-school-notice"]["lastScanCompletedAt"] = "2026-07-29"
        cases.append(invalid_timestamp)
        missing_bootstrap_coverage = copy.deepcopy(value)
        missing_bootstrap_coverage["sources"]["knu-school-notice"]["coverageStartPstSn"] = None
        cases.append(missing_bootstrap_coverage)
        prebootstrap_frontier = copy.deepcopy(value)
        prebootstrap_frontier["sources"]["knu-school-notice"]["bootstrapCompleted"] = False
        prebootstrap_frontier["sources"]["knu-school-notice"]["coverageStartPstSn"] = None
        cases.append(prebootstrap_frontier)

        for malformed in cases:
            with self.subTest(malformed=malformed):
                with self.assertRaises(IncrementalCollectionError):
                    load_incremental_checkpoint(malformed, {"knu-school-notice": "720"})

    def test_registry_aware_checkpoint_enforces_frontier_window_and_hash_backing(
        self,
    ) -> None:
        registry = load_incremental_registry(VALID_REGISTRY)
        value = {
            "schemaVersion": CHECKPOINT_V2_SCHEMA,
            "institutionId": "kangwon.ac.kr",
            "sources": {"knu-school-notice": valid_state("720")},
        }

        shorter = copy.deepcopy(value)
        shorter["sources"]["knu-school-notice"]["frontierPstSns"] = [
            "2518",
            "2517",
        ]
        checkpoint = load_incremental_checkpoint(shorter, registry)
        self.assertEqual(
            checkpoint.sources["knu-school-notice"].frontier_pst_sns,
            ("2518", "2517"),
        )

        oversized = copy.deepcopy(value)
        oversized_state = oversized["sources"]["knu-school-notice"]
        oversized_state["frontierPstSns"] = [
            "2518",
            "2517",
            "2516",
            "2515",
            "2514",
            "2513",
        ]
        for field in (
            "sourceNoticeContentHashes",
            "sourceNoticeObservationHashes",
            "sourceNoticeMetadataFingerprints",
        ):
            oversized_state[field].update(
                {
                    "2515": "b" * 64,
                    "2514": "c" * 64,
                    "2513": "d" * 64,
                }
            )

        unhashed_frontier = copy.deepcopy(value)
        del unhashed_frontier["sources"]["knu-school-notice"][
            "sourceNoticeObservationHashes"
        ]["2517"]

        unhashed_coverage = copy.deepcopy(value)
        del unhashed_coverage["sources"]["knu-school-notice"][
            "sourceNoticeMetadataFingerprints"
        ]["2510"]

        for malformed in (oversized, unhashed_frontier, unhashed_coverage):
            with self.subTest(malformed=malformed):
                with self.assertRaisesRegex(
                    IncrementalCollectionError,
                    "incremental_checkpoint_invalid",
                ):
                    load_incremental_checkpoint(malformed, registry)

    def test_checkpoint_preserves_partial_bootstrap_and_unhashed_pending_retries(
        self,
    ) -> None:
        registry = load_incremental_registry(VALID_REGISTRY)
        pending_retry = {
            "schemaVersion": CHECKPOINT_V2_SCHEMA,
            "institutionId": "kangwon.ac.kr",
            "sources": {"knu-school-notice": valid_state("720")},
        }
        pending_retry["sources"]["knu-school-notice"]["pendingPstSns"] = ["2520"]
        checkpoint = load_incremental_checkpoint(pending_retry, registry)
        self.assertEqual(
            checkpoint.sources["knu-school-notice"].pending_pst_sns,
            ("2520",),
        )

        partial_bootstrap = copy.deepcopy(pending_retry)
        state = partial_bootstrap["sources"]["knu-school-notice"]
        state["bootstrapCompleted"] = False
        state["coverageStartPstSn"] = None
        state["frontierPstSns"] = []
        checkpoint = load_incremental_checkpoint(partial_bootstrap, registry)
        self.assertFalse(
            checkpoint.sources["knu-school-notice"].bootstrap_completed
        )

    def test_rejects_symlink_and_repository_local_checkpoint_paths(self) -> None:
        value = {
            "schemaVersion": CHECKPOINT_V2_SCHEMA,
            "institutionId": "kangwon.ac.kr",
            "sources": {},
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            private_path = root / "checkpoint.json"
            private_path.write_text(json.dumps(value), encoding="utf-8")
            private_path.chmod(0o600)
            self.assertEqual(load_incremental_checkpoint(private_path, {}).sources, {})

            link = root / "checkpoint-link.json"
            link.symlink_to(private_path)
            with self.assertRaises(IncrementalCollectionError):
                load_incremental_checkpoint(link, {})

        repository_root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory(dir=repository_root) as temporary:
            local_path = Path(temporary) / "checkpoint.json"
            local_path.write_text(json.dumps(value), encoding="utf-8")
            local_path.chmod(0o600)
            with self.assertRaises(IncrementalCollectionError):
                load_incremental_checkpoint(local_path, {})


class IncrementalHashTests(unittest.TestCase):
    def test_metadata_fingerprint_tracks_stable_list_metadata_only(self) -> None:
        item = ListItem(
            board_id="720",
            pst_sn="2518",
            detail_url="https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=2518",
            title="장학 공고",
            notice_no="2518",
            campus_label="춘천",
            author_label="학생처",
            published_at="2026-07-29",
            application_period_start="2026-08-01",
            application_period_end="2026-08-07",
            views="10",
            pinned=False,
            parse_source="fixture",
            list_position=1,
        )

        self.assertEqual(metadata_fingerprint(item), metadata_fingerprint(item))
        self.assertNotEqual(metadata_fingerprint(item), metadata_fingerprint(replace(item, campus_label="삼척")))
        self.assertEqual(metadata_fingerprint(item), metadata_fingerprint(replace(item, views="999", list_position=9)))

    def test_observation_hash_excludes_runtime_and_volatile_fields(self) -> None:
        base_notice = {
            "pstSn": "2518",
            "title": "장학 공고",
            "publishedAt": "2026-07-29",
            "campusLabel": "춘천",
            "authorLabel": "학생처",
            "applicationPeriodStart": "2026-08-01",
            "applicationPeriodEnd": "2026-08-07",
            "pinned": False,
            "bodyText": "본문",
            "attachments": [{"name": "guide.pdf", "url": "https://example.test/guide.pdf"}],
            "views": "10",
            "crawler": {"crawledAt": "now", "localPath": "/tmp/notice.html", "downloadStatus": "ok"},
            "runtimeMetrics": {"elapsedMs": 1},
        }

        self.assertEqual(
            observation_hash(base_notice),
            observation_hash({**base_notice, "crawler": {"crawledAt": "later"}}),
        )
        self.assertNotEqual(observation_hash(base_notice), observation_hash({**base_notice, "title": "변경 공고"}))

    def test_foundation_writer_keeps_content_identity_separate_from_list_observation(
        self,
    ) -> None:
        foundation = load_foundation()
        board = {
            "boardId": "720",
            "name": "학교공지",
            "category": "academic",
            "priority": 1,
            "aliasBoardIds": [],
        }

        def write_notice(root: Path, campus: str) -> dict[str, object]:
            raw_path = root / "raw" / "details" / "720-9201.html"
            raw_path.parent.mkdir(parents=True)
            raw_path.write_text("<html>same raw detail</html>", encoding="utf-8")
            list_item = foundation.ListItem(
                row_index=1,
                board_id="720",
                pst_sn="9201",
                url="https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9201",
                title="동일 공지",
                notice_no="9201",
                campus=campus,
                author="학사지원",
                published_at="2026-07-29",
            )
            detail = foundation.DetailProbe(
                board_id="720",
                category="academic",
                pst_sn="9201",
                title="동일 공지",
                url=list_item.url,
                status="ok",
                elapsed_ms=None,
                body_chars=7,
                attachment_count=0,
                attachments=[],
                raw_html_sha256="a" * 64,
                list_item=list_item,
            )
            path = foundation.write_normalized_notice(
                root,
                board,
                detail,
                "동일한 본문",
                [],
                "2026-07-29T12:00:00+00:00",
                raw_path,
            )
            return json.loads(path.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as first_temporary:
            with tempfile.TemporaryDirectory() as second_temporary:
                first = write_notice(Path(first_temporary), "춘천")
                second = write_notice(Path(second_temporary), "삼척")

        self.assertEqual(first["contentHash"], second["contentHash"])
        self.assertNotEqual(observation_hash(first), observation_hash(second))
        self.assertNotIn("observationHash", first)
        self.assertNotIn("observationHash", second)


if __name__ == "__main__":
    unittest.main()
