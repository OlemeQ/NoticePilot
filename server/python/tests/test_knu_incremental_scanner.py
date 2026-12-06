from __future__ import annotations

import copy
import importlib.util
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "server/python"))

import knu_repeatable_ingestion as repeatable  # noqa: E402
import knu_incremental_scanner as scanner  # noqa: E402
from knu_incremental_contracts import (  # noqa: E402
    REGISTRY_V2_SCHEMA,
    IncrementalCollectionError,
    IncrementalSourceSpec,
    IncrementalSourceState,
    ListItem,
    ListPageResult,
    SCAN_RECEIPT_V1_SCHEMA,
    metadata_fingerprint,
)
from knu_incremental_scanner import RequestBudget  # noqa: E402
from knu_public_bbs_adapters import make_board_adapter  # noqa: E402
from knu_repeatable_ingestion import (  # noqa: E402
    HttpResponse,
    SourceNetworkClient,
    SourceSpec,
)

FIXTURES = Path(__file__).with_name("fixtures") / "knu_incremental"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def load_foundation() -> object:
    path = ROOT / "packages/noticepilot-knu-crawler/knu_crawler_probe.py"
    specification = importlib.util.spec_from_file_location(
        "test_knu_scanner_foundation",
        path,
    )
    if specification is None or specification.loader is None:
        raise RuntimeError("foundation unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


def make_source_spec(
    *,
    maximum_pages: int = 2,
    maximum_notices: int = 20,
    frontier_window_size: int = 4,
) -> IncrementalSourceSpec:
    return IncrementalSourceSpec(
        source_id="knu-school-notice",
        board_id="720",
        mode="incremental",
        complete_list_snapshot=False,
        page_size=10,
        maximum_pages=maximum_pages,
        maximum_notices=maximum_notices,
        maximum_source_http_requests=20,
        frontier_window_size=frontier_window_size,
    )


def make_item(
    pst_sn: str,
    *,
    pinned: bool = False,
    title: str | None = None,
    list_position: int = 1,
) -> ListItem:
    return ListItem(
        board_id="720",
        pst_sn=pst_sn,
        detail_url=f"https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn={pst_sn}",
        title=title or f"Synthetic notice {pst_sn}",
        notice_no=None if pinned else pst_sn,
        campus_label="전체" if pinned else "춘천",
        author_label="학사지원",
        published_at="2026-07-29",
        application_period_start=None,
        application_period_end=None,
        views="1",
        pinned=pinned,
        parse_source="fixture",
        list_position=list_position,
    )


def make_page(
    page_index: int,
    items: tuple[ListItem, ...],
    *,
    next_page_index: int | None = None,
) -> ListPageResult:
    return ListPageResult(
        board_id="720",
        page_index=page_index,
        items=items,
        has_next_page=next_page_index is not None,
        next_page_index=next_page_index,
        diagnostics=(),
        terminal_evidence=next_page_index is None,
    )


def make_prior_state(
    *,
    frontier: tuple[str, ...] = ("9199", "9198", "9197"),
    pending: tuple[str, ...] = (),
    listed_items: tuple[ListItem, ...] = (),
) -> IncrementalSourceState:
    fingerprints = {
        item.pst_sn: metadata_fingerprint(item)
        for item in listed_items
    }
    return IncrementalSourceState(
        board_id="720",
        bootstrap_completed=True,
        coverage_start_pst_sn="9100",
        frontier_pst_sns=frontier,
        pending_pst_sns=pending,
        source_notice_content_hashes={item.pst_sn: "a" * 64 for item in listed_items},
        source_notice_observation_hashes={item.pst_sn: "b" * 64 for item in listed_items},
        source_notice_metadata_fingerprints=fingerprints,
        last_clean_batch_id="batch-" + "c" * 64,
        last_successful_batch_id="batch-" + "d" * 64,
        last_scan_completed_at="2026-07-29T00:00:00+00:00",
        last_scan_page_count=2,
    )


def run_scan(test_case: unittest.TestCase, **kwargs: object) -> object:
    scan = getattr(scanner, "scan_list_pages", None)
    test_case.assertIsNotNone(scan, "scan_list_pages must be implemented")
    return scan(**kwargs)


def make_detail_outcome(
    test_case: unittest.TestCase,
    pst_sn: str,
    *,
    state: str = "normalized",
    content_hash: str | None = None,
    observation_hash: str | None = None,
    failure_code: str | None = None,
) -> object:
    outcome_type = getattr(scanner, "DetailOutcome", None)
    test_case.assertIsNotNone(outcome_type, "DetailOutcome must be implemented")
    return outcome_type(
        pst_sn=pst_sn,
        state=state,
        content_hash=content_hash,
        observation_hash=observation_hash,
        failure_code=failure_code,
    )


def finalize_scan(test_case: unittest.TestCase, **kwargs: object) -> tuple[object, object]:
    finalize = getattr(scanner, "finalize_source_scan", None)
    test_case.assertIsNotNone(finalize, "finalize_source_scan must be implemented")
    kwargs.setdefault("registry_schema", REGISTRY_V2_SCHEMA)
    kwargs.setdefault("maximum_run_http_requests", 30)
    return finalize(**kwargs)


class ListScannerPaginationContractTests(unittest.TestCase):
    def test_skipped_forward_page_is_pagination_invalid_without_foundation(self) -> None:
        pages = {
            1: make_page(1, (make_item("9201"),), next_page_index=3),
        }

        plan = run_scan(
            self,
            source_spec=make_source_spec(maximum_pages=1),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=pages.__getitem__,
        )

        self.assertEqual((plan.state, plan.stop_reason), ("failed", "pagination_invalid"))


class SourceUrlPolicyTests(unittest.TestCase):
    def test_rejects_blank_duplicate_detail_identifier_before_dns(self) -> None:
        resolver_calls = 0

        def forbidden_resolver(
            _hostname: str,
        ) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            return ["93.184.216.34"]

        with self.assertRaises(
            repeatable.IngestionError
        ) as raised:
            repeatable._validate_source_url(
                (
                    "https://www.kangwon.ac.kr"
                    "/ko/bbs/720/detail.do"
                    "?pstSn=9199&pstSn="
                ),
                "detail",
                SourceSpec(
                    "academic",
                    "720",
                    1,
                    False,
                    {},
                ),
                forbidden_resolver,
            )

        self.assertEqual(
            raised.exception.code,
            "url_policy_rejected",
        )
        self.assertEqual(
            resolver_calls,
            0,
        )

    def test_rejects_non_ascii_digit_detail_identifiers_before_dns(self) -> None:
        source = SourceSpec(
            "academic",
            "720",
            1,
            False,
            {},
        )
        non_ascii_values = (
            "٩١٩٩",
            "９１９９",
        )

        for value in non_ascii_values:
            with self.subTest(value=value):
                resolver_calls = 0

                def forbidden_resolver(
                    _hostname: str,
                ) -> list[str]:
                    nonlocal resolver_calls
                    resolver_calls += 1
                    return ["93.184.216.34"]

                url = (
                    "https://www.kangwon.ac.kr"
                    "/ko/bbs/720/detail.do"
                    f"?pstSn={value}"
                )

                with self.assertRaises(
                    repeatable.IngestionError
                ) as raised:
                    repeatable._validate_source_url(
                        url,
                        "detail",
                        source,
                        forbidden_resolver,
                    )

                self.assertEqual(
                    raised.exception.code,
                    "url_policy_rejected",
                )
                self.assertEqual(
                    resolver_calls,
                    0,
                )

    def test_accepts_ascii_digit_detail_identifier(self) -> None:
        resolver_calls = 0

        def public_resolver(
            _hostname: str,
        ) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            return ["93.184.216.34"]

        hostname, address, target = (
            repeatable._validate_source_url(
                (
                    "https://www.kangwon.ac.kr"
                    "/ko/bbs/720/detail.do"
                    "?pstSn=9199"
                ),
                "detail",
                SourceSpec(
                    "academic",
                    "720",
                    1,
                    False,
                    {},
                ),
                public_resolver,
            )
        )

        self.assertEqual(
            hostname,
            "www.kangwon.ac.kr",
        )
        self.assertEqual(
            address,
            "93.184.216.34",
        )
        self.assertEqual(
            target,
            "/ko/bbs/720/detail.do?pstSn=9199",
        )
        self.assertEqual(
            resolver_calls,
            1,
        )


class RequestBudgetTests(unittest.TestCase):
    def test_enforces_source_limit_then_preserves_run_usage_across_sources(self) -> None:
        budget = RequestBudget(run_limit=5)
        budget.begin_source(3)
        budget.consume()
        budget.consume()
        budget.consume()

        self.assertEqual((budget.source_used, budget.run_used), (3, 3))
        with self.assertRaisesRegex(
            IncrementalCollectionError,
            "maximum_source_http_requests_reached",
        ):
            budget.consume()

        budget.begin_source(3)
        budget.consume()
        budget.consume()

        with self.assertRaisesRegex(
            IncrementalCollectionError,
            "maximum_run_http_requests_reached",
        ):
            budget.consume()

    def test_rejects_invalid_source_limits(self) -> None:
        budget = RequestBudget(run_limit=5)

        for source_limit in (0, -1, True, 1.0):
            with self.subTest(source_limit=source_limit):
                with self.assertRaisesRegex(
                    IncrementalCollectionError,
                    "request_budget_invalid",
                ):
                    budget.begin_source(source_limit)

    def test_run_limit_wins_when_run_and_source_are_exhausted_together(self) -> None:
        budget = RequestBudget(run_limit=1)
        budget.begin_source(1)
        budget.consume()

        with self.assertRaisesRegex(
            IncrementalCollectionError,
            "maximum_run_http_requests_reached",
        ):
            budget.consume()


class SourceNetworkClientBudgetTests(unittest.TestCase):
    def test_counts_redirect_retry_and_robots_transport_calls_on_shared_budget(
        self,
    ) -> None:
        first_url = (
            "https://www.kangwon.ac.kr/ko/bbs/720/list.do?"
            "pageIndex=1&pageItm=10&searchGbn=0&searchOrderSort=0"
        )
        redirected_url = first_url
        robots_url = "https://www.kangwon.ac.kr/robots.txt"
        responses = iter(
            (
                HttpResponse(
                    302,
                    {"Content-Type": "text/html", "Location": redirected_url},
                    b"",
                ),
                HttpResponse(503, {"Content-Type": "text/html"}, b""),
                HttpResponse(200, {"Content-Type": "text/html"}, b"first"),
                HttpResponse(200, {"Content-Type": "text/plain"}, b"second"),
            )
        )
        transport_calls: list[str] = []

        def transport(
            url: str,
            _hostname: str,
            _address: str,
            _target: str,
        ) -> HttpResponse:
            transport_calls.append(url)
            return next(responses)

        budget = RequestBudget(run_limit=6)
        budget.begin_source(4)
        first_client = SourceNetworkClient(
            source=SourceSpec("academic", "720", 1, False, {}),
            resolver=lambda _hostname: ["8.8.8.8"],
            transport=transport,
            sleep=lambda _seconds: None,
            request_budget=budget,
        )

        self.assertEqual(first_client.fetch(first_url, "list"), (b"first", "text/html"))
        self.assertEqual(transport_calls, [first_url, redirected_url, redirected_url])
        self.assertEqual((budget.source_used, budget.run_used), (3, 3))

        budget.begin_source(2)
        second_client = SourceNetworkClient(
            source=SourceSpec("scholarship", "721", 1, False, {}),
            resolver=lambda _hostname: ["8.8.8.8"],
            transport=transport,
            sleep=lambda _seconds: None,
            request_budget=budget,
        )

        self.assertEqual(
            second_client.fetch(robots_url, "robots"),
            (b"second", "text/plain"),
        )
        self.assertEqual((budget.source_used, budget.run_used), (1, 4))
        self.assertEqual(
            transport_calls,
            [first_url, redirected_url, redirected_url, robots_url],
        )

    def test_shared_budget_replaces_legacy_per_fetch_request_cap(self) -> None:
        url = (
            "https://www.kangwon.ac.kr/ko/bbs/720/list.do?"
            "pageIndex=1&pageItm=10&searchGbn=0&searchOrderSort=0"
        )
        responses = iter(
            (
                HttpResponse(503, {"Content-Type": "text/html"}, b""),
                HttpResponse(200, {"Content-Type": "text/html"}, b"success"),
            )
        )
        budget = RequestBudget(run_limit=2)
        budget.begin_source(2)
        client = SourceNetworkClient(
            source=SourceSpec("academic", "720", 1, False, {}),
            resolver=lambda _hostname: ["8.8.8.8"],
            transport=lambda _url, _hostname, _address, _target: next(responses),
            sleep=lambda _seconds: None,
            request_budget=budget,
        )

        with mock.patch.object(repeatable, "MAX_HTTP_REQUESTS", 1):
            try:
                result = client.fetch(url, "list")
            except repeatable.IngestionError as error:
                self.fail(f"legacy request cap preempted shared budget: {error.code}")

        self.assertEqual(result, (b"success", "text/html"))
        self.assertEqual((budget.source_used, budget.run_used), (2, 2))

    def test_charges_shared_budget_when_transport_raises(self) -> None:
        url = (
            "https://www.kangwon.ac.kr/ko/bbs/720/list.do?"
            "pageIndex=1&pageItm=10&searchGbn=0&searchOrderSort=0"
        )
        transport_calls = 0

        def raising_transport(
            _url: str,
            _hostname: str,
            _address: str,
            _target: str,
        ) -> HttpResponse:
            nonlocal transport_calls
            transport_calls += 1
            raise RuntimeError("transport failed")

        budget = RequestBudget(run_limit=3)
        budget.begin_source(3)
        client = SourceNetworkClient(
            source=SourceSpec("academic", "720", 1, False, {}),
            resolver=lambda _hostname: ["8.8.8.8"],
            transport=raising_transport,
            sleep=lambda _seconds: None,
            request_budget=budget,
        )

        with self.assertRaisesRegex(RuntimeError, "transport failed"):
            client.fetch(url, "list")

        self.assertEqual(transport_calls, 1)
        self.assertEqual((budget.source_used, budget.run_used), (1, 1))


class ListScannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.adapter = make_board_adapter("720", load_foundation())
        cls.fixture_pages = {
            1: cls.adapter.parse_list_page(
                read_fixture("720-list-page-1.html"),
                page_index=1,
            ),
            2: cls.adapter.parse_list_page(
                read_fixture("720-list-page-2.html"),
                page_index=2,
            ),
        }

    def test_clean_bootstrap_establishes_non_pinned_frontier_from_two_pages(
        self,
    ) -> None:
        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=self.fixture_pages.__getitem__,
        )

        self.assertEqual(plan.mode, "bootstrap")
        self.assertEqual(plan.state, "clean")
        self.assertEqual(
            plan.stop_reason,
            "bootstrap_coverage_start_established",
        )
        self.assertEqual(
            tuple(item.pst_sn for item in plan.selected_items),
            ("9200", "9199", "9198", "9197", "9196"),
        )
        self.assertEqual(
            plan.next_frontier_pst_sns,
            ("9199", "9198", "9197", "9196"),
        )
        self.assertEqual(tuple(page.page_index for page in plan.pages), (1, 2))

    def test_bootstrap_requires_confirmation_before_fetching_first_page(self) -> None:
        fetched_pages: list[int] = []

        def fetch_page(page_index: int) -> ListPageResult:
            fetched_pages.append(page_index)
            return self.fixture_pages[page_index]

        with self.assertRaisesRegex(
            IncrementalCollectionError,
            "bootstrap_confirmation_required",
        ):
            run_scan(
                self,
                source_spec=make_source_spec(),
                prior_state=None,
                confirm_bootstrap=False,
                fetch_page=fetch_page,
            )

        self.assertEqual(fetched_pages, [])

    def test_bootstrap_notice_limit_is_partial_and_establishes_no_frontier(
        self,
    ) -> None:
        plan = run_scan(
            self,
            source_spec=make_source_spec(maximum_notices=4),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=self.fixture_pages.__getitem__,
        )

        self.assertEqual(plan.state, "partial")
        self.assertEqual(plan.stop_reason, "maximum_notices_reached")
        self.assertEqual(
            tuple(item.pst_sn for item in plan.listed_items),
            ("9200", "9199", "9198", "9197"),
        )
        self.assertEqual(plan.next_frontier_pst_sns, ())

    def test_empty_first_bootstrap_page_fails_without_frontier(self) -> None:
        empty_page = self.adapter.parse_list_page(
            read_fixture("list-empty.html"),
            page_index=1,
        )

        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=lambda _page_index: empty_page,
        )

        self.assertEqual(plan.state, "failed")
        self.assertEqual(plan.stop_reason, "bootstrap_empty")
        self.assertEqual(plan.pages[0].page_index, 1)
        self.assertEqual(plan.next_frontier_pst_sns, ())

    def test_empty_first_bootstrap_page_fails_before_following_pagination(
        self,
    ) -> None:
        pages = {
            1: make_page(1, (), next_page_index=2),
            2: make_page(2, (make_item("9199"),)),
        }
        fetched_pages: list[int] = []

        def fetch_page(page_index: int) -> ListPageResult:
            fetched_pages.append(page_index)
            return pages[page_index]

        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=fetch_page,
        )

        self.assertEqual(plan.state, "failed")
        self.assertEqual(plan.stop_reason, "bootstrap_empty")
        self.assertEqual(fetched_pages, [1])
        self.assertEqual(plan.next_frontier_pst_sns, ())

    def test_partial_bootstrap_cannot_authorize_bootstrap_completion(self) -> None:
        plan = run_scan(
            self,
            source_spec=make_source_spec(maximum_pages=1),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=self.fixture_pages.__getitem__,
        )

        self.assertEqual((plan.mode, plan.state), ("bootstrap", "partial"))
        self.assertFalse(plan.boundary_encountered)
        self.assertEqual(plan.next_frontier_pst_sns, ())

    def test_incremental_scan_selects_new_item_and_stops_after_frontier_page(
        self,
    ) -> None:
        new_item = make_item("9201", list_position=1)
        known_9199 = make_item("9199", list_position=2)
        known_9198 = make_item("9198", list_position=3)
        first_page = make_page(
            1,
            (new_item, known_9199, known_9198),
            next_page_index=2,
        )
        fetched_pages: list[int] = []

        def fetch_page(page_index: int) -> ListPageResult:
            fetched_pages.append(page_index)
            return first_page

        plan = run_scan(
            self,
            source_spec=make_source_spec(frontier_window_size=3),
            prior_state=make_prior_state(listed_items=(known_9199, known_9198)),
            confirm_bootstrap=False,
            fetch_page=fetch_page,
        )

        self.assertEqual(plan.state, "clean")
        self.assertEqual(plan.stop_reason, "known_frontier_encountered")
        self.assertEqual(plan.encountered_boundary_pst_sn, "9199")
        self.assertEqual(fetched_pages, [1])
        self.assertIn("9201", tuple(item.pst_sn for item in plan.selected_items))
        self.assertEqual(plan.next_frontier_pst_sns, ("9201", "9199", "9198"))

    def test_incremental_frontier_survives_disappearance_of_first_prior_id(
        self,
    ) -> None:
        pages = {
            1: make_page(
                1,
                (make_item("9201"), make_item("9196", list_position=2)),
                next_page_index=2,
            ),
            2: make_page(2, (make_item("9198"), make_item("9195", list_position=2))),
        }

        plan = run_scan(
            self,
            source_spec=make_source_spec(frontier_window_size=3),
            prior_state=make_prior_state(),
            confirm_bootstrap=False,
            fetch_page=pages.__getitem__,
        )

        self.assertEqual(plan.state, "clean")
        self.assertTrue(plan.boundary_encountered)
        self.assertEqual(plan.encountered_boundary_pst_sn, "9198")
        self.assertEqual(tuple(page.page_index for page in plan.pages), (1, 2))

    def test_currently_pinned_prior_frontier_id_cannot_satisfy_boundary(
        self,
    ) -> None:
        pages = {
            1: make_page(
                1,
                (make_item("9200", pinned=True), make_item("9201", list_position=2)),
                next_page_index=2,
            ),
            2: make_page(2, (make_item("9199"),)),
        }
        fetched_pages: list[int] = []

        def fetch_page(page_index: int) -> ListPageResult:
            fetched_pages.append(page_index)
            return pages[page_index]

        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=make_prior_state(
                frontier=("9200", "9199", "9198"),
            ),
            confirm_bootstrap=False,
            fetch_page=fetch_page,
        )

        self.assertEqual(plan.state, "clean")
        self.assertEqual(fetched_pages, [1, 2])
        self.assertEqual(plan.encountered_boundary_pst_sn, "9199")

    def test_missing_frontier_at_page_limit_is_partial_and_keeps_frontier(
        self,
    ) -> None:
        pages = {
            1: make_page(1, (make_item("9201"),), next_page_index=2),
            2: make_page(2, (make_item("9200"),), next_page_index=3),
        }
        prior_state = make_prior_state()

        plan = run_scan(
            self,
            source_spec=make_source_spec(maximum_pages=2),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=pages.__getitem__,
        )

        self.assertEqual(plan.state, "partial")
        self.assertEqual(plan.stop_reason, "maximum_pages_reached")
        self.assertFalse(plan.boundary_encountered)
        self.assertEqual(plan.next_frontier_pst_sns, prior_state.frontier_pst_sns)

    def test_pagination_failure_is_partial_and_preserves_preceding_selection(
        self,
    ) -> None:
        prior_state = make_prior_state()
        pages = {
            1: make_page(1, (make_item("9201"),), next_page_index=2),
            2: make_page(1, (make_item("9198"),)),
        }

        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=pages.__getitem__,
        )

        self.assertEqual(plan.state, "partial")
        self.assertEqual(plan.stop_reason, "pagination_invalid")
        self.assertEqual(
            tuple(item.pst_sn for item in plan.selected_items),
            ("9201",),
        )
        self.assertEqual(plan.next_frontier_pst_sns, prior_state.frontier_pst_sns)

    def test_incremental_revalidates_page_one_known_pinned_pending_and_changed(
        self,
    ) -> None:
        pinned = make_item("9200", pinned=True, list_position=1)
        new_item = make_item("9201", list_position=2)
        known = make_item("9199", list_position=3)
        changed = make_item("9198", title="Changed title", list_position=4)
        pending = make_item("9197", list_position=5)
        prior_changed = replace(changed, title="Prior title")
        first_page = make_page(
            1,
            (pinned, new_item, known, changed, pending),
            next_page_index=2,
        )
        prior_state = make_prior_state(
            pending=("9197",),
            listed_items=(known, prior_changed, pending),
        )

        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: first_page,
        )

        self.assertEqual(
            tuple(item.pst_sn for item in plan.selected_items),
            ("9200", "9201", "9199", "9198", "9197"),
        )
        self.assertEqual(plan.pending_pst_sns, ("9197",))

    def test_same_pinned_duplicate_is_ignored_without_diagnostic(self) -> None:
        pages = {
            1: make_page(
                1,
                (make_item("9200", pinned=True), make_item("9199", list_position=2)),
                next_page_index=2,
            ),
            2: make_page(
                2,
                (make_item("9200", pinned=True), make_item("9198", list_position=2)),
            ),
        }

        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=pages.__getitem__,
        )

        self.assertEqual(plan.state, "clean")
        self.assertEqual(
            tuple(item.pst_sn for item in plan.listed_items),
            ("9200", "9199", "9198"),
        )
        self.assertNotIn("duplicate_row_repeated", plan.diagnostics)

    def test_same_non_pinned_duplicate_is_clean_with_diagnostic(self) -> None:
        repeated = make_item("9199")
        pages = {
            1: make_page(1, (repeated,), next_page_index=2),
            2: make_page(2, (repeated, make_item("9198", list_position=2))),
        }

        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=pages.__getitem__,
        )

        self.assertEqual(plan.state, "clean")
        self.assertEqual(
            tuple(item.pst_sn for item in plan.listed_items),
            ("9199", "9198"),
        )
        self.assertEqual(plan.diagnostics, ("duplicate_row_repeated",))

    def test_duplicate_rows_do_not_consume_maximum_notice_budget(self) -> None:
        repeated = make_item("9199")
        pages = {
            1: make_page(1, (repeated,), next_page_index=2),
            2: make_page(2, (repeated, make_item("9198", list_position=2))),
        }

        plan = run_scan(
            self,
            source_spec=make_source_spec(maximum_notices=2),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=pages.__getitem__,
        )

        self.assertEqual(plan.state, "clean")
        self.assertEqual(
            tuple(item.pst_sn for item in plan.listed_items),
            ("9199", "9198"),
        )
        self.assertEqual(plan.diagnostics, ("duplicate_row_repeated",))

    def test_conflicting_duplicate_is_partial_and_does_not_advance_frontier(
        self,
    ) -> None:
        pages = {
            1: make_page(1, (make_item("9199"),), next_page_index=2),
            2: make_page(
                2,
                (make_item("9199", title="Conflicting title"),),
            ),
        }

        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=pages.__getitem__,
        )

        self.assertEqual(plan.state, "partial")
        self.assertEqual(plan.stop_reason, "duplicate_metadata_conflict")
        self.assertEqual(plan.diagnostics, ("duplicate_metadata_conflict",))
        self.assertEqual(
            tuple(item.title for item in plan.listed_items),
            ("Synthetic notice 9199",),
        )
        self.assertEqual(plan.next_frontier_pst_sns, ())


class SourceScanFinalizationTests(unittest.TestCase):
    batch_id = "batch-" + "e" * 64
    completed_at = "2026-07-29T12:00:00+00:00"

    def test_partial_detail_updates_successful_hashes_and_retries_without_frontier_advance(
        self,
    ) -> None:
        pinned = make_item("9200", pinned=True)
        new_item = make_item("9201", list_position=2)
        known = make_item("9199", list_position=3)
        prior_state = make_prior_state(listed_items=(known,))
        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: make_page(1, (pinned, new_item, known)),
        )
        outcomes = (
            make_detail_outcome(
                self,
                "9200",
                state="failed",
                failure_code="detail_unavailable",
            ),
            make_detail_outcome(
                self,
                "9201",
                content_hash="1" * 64,
                observation_hash="2" * 64,
            ),
            make_detail_outcome(
                self,
                "9199",
                content_hash="a" * 64,
                observation_hash="b" * 64,
            ),
        )

        result, next_state = finalize_scan(
            self,
            plan=plan,
            outcomes=outcomes,
            prior_state=prior_state,
            batch_id=self.batch_id,
            completed_at=self.completed_at,
        )

        self.assertEqual(result.state, "partial")
        self.assertEqual(next_state.pending_pst_sns, ("9200",))
        self.assertEqual(next_state.frontier_pst_sns, prior_state.frontier_pst_sns)
        self.assertIn("9201", next_state.source_notice_content_hashes)
        self.assertIn("9201", next_state.source_notice_observation_hashes)
        self.assertEqual(next_state.last_clean_batch_id, prior_state.last_clean_batch_id)
        self.assertEqual(result.failure_codes, ("detail_unavailable",))

    def test_clean_bootstrap_establishes_coverage_and_non_pinned_frontier(
        self,
    ) -> None:
        pinned = make_item("9202", pinned=True)
        first = make_item("9201", list_position=2)
        oldest = make_item("9200", list_position=3)
        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=None,
            confirm_bootstrap=True,
            fetch_page=lambda _page_index: make_page(1, (pinned, first, oldest)),
        )
        outcomes = tuple(
            make_detail_outcome(
                self,
                item.pst_sn,
                content_hash=str(index) * 64,
                observation_hash=str(index + 3) * 64,
            )
            for index, item in enumerate(plan.selected_items, start=1)
        )

        result, next_state = finalize_scan(
            self,
            plan=plan,
            outcomes=outcomes,
            prior_state=None,
            batch_id=self.batch_id,
            completed_at=self.completed_at,
        )

        self.assertEqual(result.state, "clean")
        self.assertTrue(next_state.bootstrap_completed)
        self.assertEqual(next_state.coverage_start_pst_sn, "9200")
        self.assertEqual(next_state.frontier_pst_sns, ("9201", "9200"))
        self.assertEqual(next_state.last_clean_batch_id, self.batch_id)
        self.assertEqual(next_state.last_successful_batch_id, self.batch_id)
        self.assertEqual(next_state.last_scan_completed_at, self.completed_at)
        self.assertEqual(next_state.last_scan_page_count, 1)

    def test_clean_incremental_advances_state_and_classifies_revalidation(
        self,
    ) -> None:
        new_item = make_item("9201")
        changed = make_item("9199", list_position=2)
        unchanged = make_item("9198", list_position=3)
        pending = make_item("9197", list_position=4)
        prior_state = make_prior_state(
            pending=("9197",),
            listed_items=(changed, unchanged, pending),
        )
        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: make_page(
                1,
                (new_item, changed, unchanged, pending),
            ),
        )
        outcomes = (
            make_detail_outcome(
                self,
                "9201",
                content_hash="1" * 64,
                observation_hash="2" * 64,
            ),
            make_detail_outcome(
                self,
                "9199",
                content_hash="a" * 64,
                observation_hash="c" * 64,
            ),
            make_detail_outcome(
                self,
                "9198",
                content_hash="a" * 64,
                observation_hash="b" * 64,
            ),
            make_detail_outcome(
                self,
                "9197",
                content_hash="a" * 64,
                observation_hash="b" * 64,
            ),
        )

        result, next_state = finalize_scan(
            self,
            plan=plan,
            outcomes=outcomes,
            prior_state=prior_state,
            batch_id=self.batch_id,
            completed_at=self.completed_at,
        )

        self.assertEqual(result.state, "clean")
        self.assertEqual(result.observed_new_pst_sns, ("9201",))
        self.assertEqual(result.observed_changed_pst_sns, ("9199",))
        self.assertEqual(
            result.observed_unchanged_revalidated_pst_sns,
            ("9198", "9197"),
        )
        self.assertEqual(next_state.frontier_pst_sns, plan.next_frontier_pst_sns)
        self.assertEqual(next_state.pending_pst_sns, ())
        self.assertEqual(next_state.last_clean_batch_id, self.batch_id)
        self.assertEqual(next_state.last_successful_batch_id, self.batch_id)
        self.assertEqual(next_state.last_scan_completed_at, self.completed_at)
        self.assertEqual(next_state.last_scan_page_count, 1)

    def test_clean_incremental_without_details_updates_clean_completion_bookkeeping(
        self,
    ) -> None:
        known = make_item("9199")
        prior_state = make_prior_state(listed_items=(known,))
        scanned_plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: make_page(1, (known,)),
        )
        plan = replace(scanned_plan, selected_items=())

        result, next_state = finalize_scan(
            self,
            plan=plan,
            outcomes=(),
            prior_state=prior_state,
            batch_id=self.batch_id,
            completed_at=self.completed_at,
        )

        self.assertEqual(result.state, "clean")
        self.assertEqual(next_state.last_clean_batch_id, self.batch_id)
        self.assertEqual(next_state.last_successful_batch_id, self.batch_id)
        self.assertEqual(next_state.last_scan_completed_at, self.completed_at)
        self.assertEqual(next_state.last_scan_page_count, 1)

    def test_finalization_rejects_prior_state_different_from_scanned_state(
        self,
    ) -> None:
        known = make_item("9199")
        scanned_state = make_prior_state(listed_items=(known,))
        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=scanned_state,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: make_page(1, (known,)),
        )
        changed_state = replace(
            scanned_state,
            last_scan_completed_at="2026-07-29T01:00:00+00:00",
        )
        outcome = make_detail_outcome(
            self,
            "9199",
            content_hash="a" * 64,
            observation_hash="b" * 64,
        )

        with self.assertRaisesRegex(
            IncrementalCollectionError,
            "source_finalization_invalid",
        ):
            finalize_scan(
                self,
                plan=plan,
                outcomes=(outcome,),
                prior_state=changed_state,
                batch_id=self.batch_id,
                completed_at=self.completed_at,
            )

    def test_failed_list_scan_returns_prior_state_unchanged(self) -> None:
        prior_state = make_prior_state()
        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: (_ for _ in ()).throw(
                IncrementalCollectionError("source_unavailable")
            ),
        )

        result, next_state = finalize_scan(
            self,
            plan=plan,
            outcomes=(),
            prior_state=prior_state,
            batch_id=self.batch_id,
            completed_at=self.completed_at,
        )

        self.assertEqual(result.state, "failed")
        self.assertIs(next_state, prior_state)

    def test_scan_receipt_is_deterministic_and_binds_replay_inputs(self) -> None:
        new_item = make_item("9201")
        known = make_item("9199", list_position=2)
        prior_state = make_prior_state(listed_items=(known,))
        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: make_page(1, (new_item, known)),
            physical_request_count=lambda: 4,
        )
        outcomes = (
            make_detail_outcome(
                self,
                "9201",
                content_hash="1" * 64,
                observation_hash="2" * 64,
            ),
            make_detail_outcome(
                self,
                "9199",
                content_hash="a" * 64,
                observation_hash="b" * 64,
            ),
        )
        first, _next_state = finalize_scan(
            self,
            plan=plan,
            outcomes=outcomes,
            prior_state=prior_state,
            batch_id=self.batch_id,
            completed_at=self.completed_at,
        )
        second, _second_state = finalize_scan(
            self,
            plan=plan,
            outcomes=outcomes,
            prior_state=prior_state,
            batch_id=self.batch_id,
            completed_at=self.completed_at,
        )

        self.assertEqual(first.receipt, second.receipt)
        self.assertEqual(first.receipt_hash, second.receipt_hash)
        self.assertEqual(first.receipt["schemaVersion"], SCAN_RECEIPT_V1_SCHEMA)
        self.assertEqual(
            first.receipt["registrySchemaVersion"],
            REGISTRY_V2_SCHEMA,
        )
        self.assertEqual(first.receipt["sourceId"], "knu-school-notice")
        self.assertEqual(first.receipt["registrySourceConfig"]["boardId"], "720")
        self.assertEqual(first.receipt["limits"]["maximumPages"], 2)
        self.assertEqual(first.receipt["limits"]["maximumRunHttpRequests"], 30)
        self.assertEqual(first.receipt["physicalRequestCount"], 4)
        self.assertEqual(len(first.receipt["orderedPageHashes"]), 1)
        self.assertEqual(first.receipt["listedPstSns"], ["9201", "9199"])
        self.assertEqual(first.receipt["selectedPstSns"], ["9201", "9199"])
        self.assertEqual(first.receipt["normalizedPstSns"], ["9201", "9199"])
        self.assertEqual(first.receipt["pendingPstSns"], [])
        self.assertEqual(
            first.receipt["priorFrontierPstSns"],
            list(prior_state.frontier_pst_sns),
        )
        self.assertEqual(
            first.receipt["nextFrontierPstSns"],
            list(plan.next_frontier_pst_sns),
        )
        self.assertEqual(first.receipt["contentHashes"]["9201"], "1" * 64)
        self.assertEqual(first.receipt["observationHashes"]["9201"], "2" * 64)
        self.assertEqual(first.receipt["stopReason"], "known_frontier_encountered")
        self.assertEqual(first.receipt["failureCodes"], [])
        self.assertEqual(
            first.receipt["priorCheckpointDigest"],
            plan.prior_state_digest,
        )
        self.assertRegex(plan.prior_state_digest, r"^[0-9a-f]{64}$")
        json.dumps(first.receipt, sort_keys=True)

    def test_scan_receipt_identity_changes_for_each_isolated_replay_input(
        self,
    ) -> None:
        new_item = make_item("9201")
        known = make_item("9199", list_position=2)
        prior_state = make_prior_state(listed_items=(known,))
        plan = run_scan(
            self,
            source_spec=make_source_spec(),
            prior_state=prior_state,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: make_page(1, (new_item, known)),
            physical_request_count=lambda: 4,
        )
        outcomes = (
            make_detail_outcome(
                self,
                "9201",
                content_hash="1" * 64,
                observation_hash="2" * 64,
            ),
            make_detail_outcome(
                self,
                "9199",
                content_hash="a" * 64,
                observation_hash="b" * 64,
            ),
        )
        result, _next_state = finalize_scan(
            self,
            plan=plan,
            outcomes=outcomes,
            prior_state=prior_state,
            batch_id=self.batch_id,
            completed_at=self.completed_at,
        )
        receipt = copy.deepcopy(result.receipt)
        receipt.pop("completedAt")
        receipt["listPages"] = [
            {
                "pageIndex": 1,
                "rawPath": "raw/lists/knu-school-notice/page-0001.html",
                "rawSha256": "3" * 64,
                "parsedRowCount": 2,
                "diagnostics": [],
            }
        ]

        def identity(value: dict[str, object]) -> tuple[str, str]:
            receipt_hash = scanner._canonical_hash(value)
            scan_result = replace(
                result,
                receipt=value,
                receipt_hash=receipt_hash,
            )
            outcome = SimpleNamespace(
                source=plan.source_spec,
                scan_result=scan_result,
            )
            return receipt_hash, repeatable._incremental_batch_id([outcome])

        def mutated(
            path: tuple[object, ...],
            value: object,
        ) -> dict[str, object]:
            candidate = copy.deepcopy(receipt)
            target: object = candidate
            for segment in path[:-1]:
                target = target[segment]
            target[path[-1]] = value
            return candidate

        config = copy.deepcopy(receipt["registrySourceConfig"])
        config["pageSize"] = 11
        matrix = {
            "registry schema": mutated(
                ("registrySchemaVersion",),
                "noticepilot.routeS.sourceRegistry.v3",
            ),
            "registry source config": mutated(
                ("registrySourceConfig",),
                config,
            ),
            "prior checkpoint digest": mutated(
                ("priorCheckpointDigest",),
                "4" * 64,
            ),
            "page size limit": mutated(("limits", "pageSize"), 11),
            "page count limit": mutated(("limits", "maximumPages"), 3),
            "notice count limit": mutated(("limits", "maximumNotices"), 21),
            "source request limit": mutated(
                ("limits", "maximumSourceHttpRequests"),
                21,
            ),
            "run request limit": mutated(
                ("limits", "maximumRunHttpRequests"),
                31,
            ),
            "frontier window limit": mutated(
                ("limits", "frontierWindowSize"),
                5,
            ),
            "physical request count": mutated(
                ("physicalRequestCount",),
                5,
            ),
            "ordered page hashes": mutated(
                ("orderedPageHashes", 0),
                "5" * 64,
            ),
            "raw page hashes": mutated(
                ("listPages", 0, "rawSha256"),
                "6" * 64,
            ),
            "listed IDs": mutated(
                ("listedPstSns",),
                ["9202", *receipt["listedPstSns"]],
            ),
            "selected IDs": mutated(
                ("selectedPstSns",),
                ["9202", *receipt["selectedPstSns"]],
            ),
            "normalized IDs": mutated(
                ("normalizedPstSns",),
                ["9202", *receipt["normalizedPstSns"]],
            ),
            "pending IDs": mutated(("pendingPstSns",), ["9202"]),
            "prior frontier IDs": mutated(
                ("priorFrontierPstSns",),
                ["9200", *receipt["priorFrontierPstSns"]],
            ),
            "next frontier IDs": mutated(
                ("nextFrontierPstSns",),
                ["9202", *receipt["nextFrontierPstSns"]],
            ),
            "content hashes": mutated(
                ("contentHashes", "9201"),
                "7" * 64,
            ),
            "observation hashes": mutated(
                ("observationHashes", "9201"),
                "8" * 64,
            ),
            "metadata hashes": mutated(
                ("metadataFingerprints", "9201"),
                "9" * 64,
            ),
            "stop reason": mutated(("stopReason",), "end_of_list"),
            "failure codes": mutated(
                ("failureCodes",),
                ["detail_unavailable"],
            ),
        }
        baseline_hash, baseline_batch_id = identity(receipt)
        for label, candidate in matrix.items():
            with self.subTest(input=label):
                receipt_hash, batch_id = identity(candidate)
                self.assertNotEqual(receipt_hash, baseline_hash)
                self.assertNotEqual(batch_id, baseline_batch_id)


if __name__ == "__main__":
    unittest.main()
