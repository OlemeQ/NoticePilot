from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import json
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "knu_repeatable_ingestion.py"
MODULE_NAME = "knu_incremental_cli_under_test"


def load_module() -> object:
    specification = importlib.util.spec_from_file_location(MODULE_NAME, SCRIPT_PATH)
    if specification is None or specification.loader is None:
        raise RuntimeError("incremental CLI module unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[MODULE_NAME] = module
    specification.loader.exec_module(module)
    return module


MODULE = load_module()


class StubResult:
    exit_code = 0

    @staticmethod
    def stdout_json() -> str:
        return '{"status":"ingested","result":"clean"}'


class IncrementalCliTests(unittest.TestCase):
    def test_main_forwards_confirm_bootstrap_true(self) -> None:
        captured: dict[str, object] = {}

        def run_ingestion(**kwargs: object) -> StubResult:
            captured.update(kwargs)
            return StubResult()

        stdout = StringIO()
        stderr = StringIO()
        with patch.object(MODULE, "run_ingestion", side_effect=run_ingestion):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = MODULE.main(
                    [
                        "run",
                        "--foundation-root",
                        "/private/foundation",
                        "--state-root",
                        "/private/state",
                        "--source-registry",
                        "/private/registry.json",
                        "--confirm-live",
                        "--confirm-bootstrap",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertTrue(captured["confirm_live"])
        self.assertTrue(captured["confirm_bootstrap"])
        self.assertEqual(captured["foundation_root"], "/private/foundation")
        self.assertEqual(captured["state_root"], "/private/state")
        self.assertEqual(captured["source_registry"], "/private/registry.json")
        self.assertEqual(stderr.getvalue(), "")
        self.assertIn('"status":"ingested"', stdout.getvalue())

    def test_main_defaults_confirm_bootstrap_false(self) -> None:
        captured: dict[str, object] = {}

        def run_ingestion(**kwargs: object) -> StubResult:
            captured.update(kwargs)
            return StubResult()

        stdout = StringIO()
        stderr = StringIO()
        with patch.object(MODULE, "run_ingestion", side_effect=run_ingestion):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = MODULE.main(
                    [
                        "run",
                        "--foundation-root",
                        "/private/foundation",
                        "--state-root",
                        "/private/state",
                        "--source-registry",
                        "/private/registry.json",
                        "--confirm-live",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertTrue(captured["confirm_live"])
        self.assertFalse(captured["confirm_bootstrap"])
        self.assertEqual(stderr.getvalue(), "")
        self.assertIn('"status":"ingested"', stdout.getvalue())

    def test_main_rejects_unknown_argument_without_usage_or_traceback(self) -> None:
        stdout = StringIO()
        stderr = StringIO()
        with patch.object(MODULE, "run_ingestion") as run_ingestion:
            with redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = MODULE.main(
                    [
                        "run",
                        "--foundation-root",
                        "/private/foundation",
                        "--state-root",
                        "/private/state",
                        "--source-registry",
                        "/private/registry.json",
                        "--confirm-live",
                        "--unknown-option",
                    ]
                )

        run_ingestion.assert_not_called()
        combined = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(exit_code, 1)
        self.assertEqual(stdout.getvalue().strip(), "")
        self.assertIn("Route S ingestion failed.", stderr.getvalue())
        self.assertNotIn("usage:", combined.lower())
        self.assertNotIn("traceback", combined.lower())
        self.assertNotIn("/private/foundation", combined.lower())
        self.assertNotIn("/private/state", combined.lower())
        self.assertNotIn("/private/registry.json", combined.lower())
        self.assertNotIn("--unknown-option", combined.lower())

    def test_v1_registry_rejects_confirm_bootstrap_before_network_activity(self) -> None:
        foundation_root = (
            Path(__file__).resolve().parents[3]
            / "packages"
            / "noticepilot-knu-crawler"
        )
        self.assertTrue(foundation_root.is_dir())
        resolver_calls = 0
        transport_calls = 0

        def resolver(_host: str) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            raise AssertionError("resolver must not be called")

        def transport(_url: str, _method: str, _user_agent: str, _kind: str) -> object:
            nonlocal transport_calls
            transport_calls += 1
            raise AssertionError("transport must not be called")

        with tempfile.TemporaryDirectory() as temporary:
            private = Path(temporary).resolve() / "private"
            private.mkdir(mode=0o700)
            private.chmod(0o700)
            registry = private / "registry.json"
            registry.write_text(
                json.dumps(
                    {
                        "schemaVersion": "noticepilot.routeS.sourceRegistry.v1",
                        "institutionId": "kangwon.ac.kr",
                        "sources": [
                            {
                                "sourceId": "academic",
                                "boardId": "720",
                                "maxDetails": 1,
                                "completeListSnapshot": False,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            registry.chmod(0o600)
            state_root = private / "state"

            with self.assertRaises(MODULE.IngestionError) as raised:
                MODULE.run_ingestion(
                    foundation_root=str(foundation_root),
                    state_root=str(state_root),
                    source_registry=str(registry),
                    source_ids=(),
                    confirm_live=True,
                    confirm_bootstrap=True,
                    resolver=resolver,
                    transport=transport,
                    sleep=lambda _seconds: None,
                )

            self.assertEqual(raised.exception.code, "argument_invalid")
            self.assertEqual(resolver_calls, 0)
            self.assertEqual(transport_calls, 0)
            self.assertFalse(state_root.exists())


if __name__ == "__main__":
    unittest.main()
