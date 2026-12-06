from __future__ import annotations

import importlib
import subprocess
import sys
import unittest
from pathlib import Path


SERVER_PYTHON_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = Path(__file__).resolve().parents[3] / "packages" / "noticepilot-knu-crawler"
for module_root in (SERVER_PYTHON_ROOT, PACKAGE_ROOT):
    if str(module_root) not in sys.path:
        sys.path.insert(0, str(module_root))

from knu_incremental_contracts import IncrementalSourceSpec  # noqa: E402
from knu_incremental_scanner import RequestBudget  # noqa: E402


def _import_required(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        raise AssertionError(f"missing stable shared module: {name}") from error


def _source() -> IncrementalSourceSpec:
    return IncrementalSourceSpec(
        source_id="published-notice-test-720",
        board_id="720",
        mode="incremental",
        complete_list_snapshot=False,
        page_size=10,
        maximum_pages=2,
        maximum_notices=60,
        maximum_source_http_requests=8,
        frontier_window_size=3,
    )


class SharedSourceTransportContractTests(unittest.TestCase):
    def test_published_consumers_load_without_historical_ingestion(self) -> None:
        script = f"""
import builtins
import sys

sys.path.insert(0, {str(SERVER_PYTHON_ROOT)!r})
sys.path.insert(0, {str(PACKAGE_ROOT)!r})

original_import = builtins.__import__

def guarded_import(name, *args, **kwargs):
    if name == "knu_repeatable_ingestion":
        raise AssertionError("published consumer imported historical ingestion")
    return original_import(name, *args, **kwargs)

builtins.__import__ = guarded_import

import knu_foundation_loader as foundation_loader
import knu_published_notice_calendar_operator as operator
import knu_published_notice_calendar_personal_refresh as personal_refresh
import knu_source_transport as shared

assert operator.IngestionError is shared.IngestionError
assert operator.SourceNetworkClient is shared.SourceNetworkClient
assert operator.SourceRobotsPolicy is shared.SourceRobotsPolicy
assert operator.decode_html is shared.decode_html
assert personal_refresh.SourceNetworkClient is shared.SourceNetworkClient
defaults = personal_refresh.run_personal_refresh.__kwdefaults__
assert defaults["foundation_loader"] is foundation_loader.load_foundation
assert defaults["resolver"] is shared.system_resolver
assert defaults["transport"] is shared.real_transport
"""
        completed = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=SERVER_PYTHON_ROOT.parents[1],
            capture_output=True,
            check=False,
            text=True,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_shared_exports_preserve_historical_compatibility_identity(self) -> None:
        shared = _import_required("knu_source_transport")
        foundation_loader = _import_required("knu_foundation_loader")
        live = importlib.import_module("knu_live_ingestion")
        repeatable = importlib.import_module("knu_repeatable_ingestion")

        self.assertIs(repeatable.IngestionError, shared.IngestionError)
        self.assertIs(repeatable.HttpResponse, shared.HttpResponse)
        self.assertIs(repeatable.SourceNetworkClient, shared.SourceNetworkClient)
        self.assertIs(repeatable.SourceRobotsPolicy, shared.SourceRobotsPolicy)
        self.assertIs(live.IngestionError, shared.IngestionError)
        self.assertIs(live.HttpResponse, shared.HttpResponse)
        self.assertIs(live._decode_html, shared.decode_html)
        self.assertIs(live._system_resolver, shared.system_resolver)
        self.assertIs(live._real_transport, shared.real_transport)
        self.assertIs(live._load_foundation, foundation_loader.load_foundation)

    def test_source_client_exposes_explicit_published_notice_capabilities(self) -> None:
        shared = _import_required("knu_source_transport")
        request_budget = RequestBudget(run_limit=8)
        request_budget.begin_source(8)
        client = shared.SourceNetworkClient(
            source=_source(),
            resolver=lambda _hostname: ["93.184.216.34"],
            transport=lambda *_args: shared.HttpResponse(
                200,
                {"Content-Type": "text/html; charset=utf-8"},
                b"ok",
            ),
            sleep=lambda _seconds: None,
            request_budget=request_budget,
        )

        self.assertEqual(client.source_board_id, "720")
        self.assertTrue(client.enforces_paged_list_query)
        self.assertTrue(client.uses_request_budget(request_budget))
        self.assertFalse(client.uses_request_budget(RequestBudget(run_limit=8)))

        body, content_type = client.fetch(
            "https://www.kangwon.ac.kr/ko/bbs/720/list.do?"
            "pageIndex=1&pageItm=10&searchGbn=0&searchOrderSort=0",
            "list",
        )
        self.assertEqual(body, b"ok")
        self.assertEqual(content_type, "text/html; charset=utf-8")
        self.assertEqual(request_budget.run_used, 1)
        self.assertEqual(request_budget.source_used, 1)

    def test_foundation_loader_loads_the_real_probe(self) -> None:
        foundation_loader = _import_required("knu_foundation_loader")

        foundation = foundation_loader.load_foundation(PACKAGE_ROOT)

        self.assertTrue(callable(foundation.parse_list_items))
        self.assertTrue(callable(foundation.BeautifulSoup))


if __name__ == "__main__":
    unittest.main()
