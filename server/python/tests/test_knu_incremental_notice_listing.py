from __future__ import annotations

import importlib.util
import inspect
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "server/python"))
sys.path.insert(0, str(ROOT / "packages/noticepilot-knu-crawler"))

from knu_incremental_contracts import (  # noqa: E402
    IncrementalCollectionError,
    IncrementalSourceSpec,
    ListPageResult,
)
from knu_notice_listing_collection import (  # noqa: E402
    ListingScanResult,
    scan_notice_listing_pages,
)
from knu_public_bbs_adapters import make_board_adapter  # noqa: E402
from noticepilot_published_notice_calendar import (  # noqa: E402
    COLLECTION_CHECKPOINT_SCHEMA,
    ListingCollectionCheckpoint,
)


FIXTURES = Path(__file__).with_name("fixtures") / "knu_incremental"
OBSERVED_AT = "2026-08-16T03:04:05Z"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def load_foundation() -> object:
    path = ROOT / "packages/noticepilot-knu-crawler/knu_crawler_probe.py"
    specification = importlib.util.spec_from_file_location(
        "test_knu_listing_foundation",
        path,
    )
    if specification is None or specification.loader is None:
        raise RuntimeError("foundation unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


def source_spec(
    board_id: str,
    *,
    maximum_pages: int = 2,
    maximum_notices: int = 20,
    frontier_window_size: int = 3,
) -> IncrementalSourceSpec:
    return IncrementalSourceSpec(
        source_id=f"knu-{board_id}",
        board_id=board_id,
        mode="incremental",
        complete_list_snapshot=False,
        page_size=10,
        maximum_pages=maximum_pages,
        maximum_notices=maximum_notices,
        maximum_source_http_requests=10,
        frontier_window_size=frontier_window_size,
    )


def stored_checkpoint(result: ListingScanResult) -> ListingCollectionCheckpoint:
    update = result.checkpoint_update
    if update is None:
        raise AssertionError("clean bootstrap must produce a checkpoint update")
    return ListingCollectionCheckpoint(
        schema_version=COLLECTION_CHECKPOINT_SCHEMA,
        institution_id=update.institution_id,
        board_id=update.board_id,
        generation=1,
        bootstrap_completed=True,
        frontier_notice_ids=update.next_frontier_notice_ids,
        last_clean_at=update.observed_at,
        updated_at=update.observed_at,
    )


class KnuNoticeListingScannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.foundation = load_foundation()

    def fixture_fetcher(self, adapter: object) -> tuple[object, list[int]]:
        pages = {
            index: adapter.parse_list_page(
                read_fixture(f"{adapter.board_id}-list-page-{index}.html"),
                page_index=index,
            )
            for index in (1, 2)
        }
        calls: list[int] = []

        def fetch_page(page_index: int) -> ListPageResult:
            calls.append(page_index)
            return pages[page_index]

        return fetch_page, calls

    def confirmed_bootstrap(self, board_id: str) -> ListingScanResult:
        adapter = make_board_adapter(board_id, self.foundation)
        fetch_page, _calls = self.fixture_fetcher(adapter)
        return scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec(board_id),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=fetch_page,
            observed_at=OBSERVED_AT,
        )

    def test_clean_confirmed_bootstraps_for_both_authorized_boards(self) -> None:
        expected_ids = {
            "720": ("9200", "9199", "9198", "9197", "9196"),
            "721": ("8200", "8199", "8198", "8197", "8196"),
        }

        for board_id in ("720", "721"):
            with self.subTest(board_id=board_id):
                result = self.confirmed_bootstrap(board_id)

                self.assertEqual(result.state, "clean")
                self.assertEqual(result.stop_reason, "bootstrap_end_of_list")
                self.assertEqual(
                    tuple(listing.notice_id for listing in result.listings),
                    expected_ids[board_id],
                )
                by_notice_id = {
                    listing.notice_id: listing for listing in result.listings
                }
                regular_id = "9199" if board_id == "720" else "8199"
                other_campus_id = "9198" if board_id == "720" else "8198"
                self.assertEqual(
                    by_notice_id[regular_id].campus.campuses,
                    ("chuncheon",),
                )
                self.assertEqual(
                    by_notice_id[other_campus_id].campus.campuses,
                    ("samcheok",),
                )
                self.assertEqual(result.valid_count, 5)
                self.assertEqual(result.invalid_count, 0)
                self.assertEqual(result.page_count, 2)
                self.assertEqual(result.physical_request_count, 2)
                self.assertIsNotNone(result.checkpoint_update)
                self.assertEqual(result.failure_codes, ())

    def test_second_scan_stops_cleanly_at_stored_frontier(self) -> None:
        bootstrap = self.confirmed_bootstrap("720")
        checkpoint = stored_checkpoint(bootstrap)
        adapter = make_board_adapter("720", self.foundation)
        fetch_page, calls = self.fixture_fetcher(adapter)

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720"),
            prior_checkpoint=checkpoint,
            confirm_bootstrap=False,
            fetch_page=fetch_page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "clean")
        self.assertEqual(result.stop_reason, "known_frontier_encountered")
        self.assertEqual(calls, [1, 2])
        self.assertEqual(result.page_count, 2)
        self.assertEqual(
            result.checkpoint_update.expected_generation,
            checkpoint.generation,
        )

    def test_invalid_row_is_counted_omitted_and_blocks_checkpoint(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        parsed = adapter.parse_list_page(
            read_fixture("720-list-page-2.html"),
            page_index=1,
        )
        invalid = replace(parsed.items[1], published_at=None)
        page = replace(
            parsed,
            items=(parsed.items[0], invalid, parsed.items[2]),
        )

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720"),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda _page_index: page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "partial")
        self.assertEqual(result.stop_reason, "invalid_rows")
        self.assertEqual(result.invalid_count, 1)
        self.assertEqual(result.valid_count, 2)
        self.assertNotIn("9197", tuple(item.notice_id for item in result.listings))
        self.assertIsNone(result.checkpoint_update)

    def test_identical_duplicates_are_deduplicated(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        parsed = adapter.parse_list_page(
            read_fixture("720-list-page-2.html"),
            page_index=1,
        )
        regular = parsed.items[1]
        third = replace(
            parsed.items[2],
            pst_sn="9195",
            detail_url=adapter.build_detail_url("9195"),
        )
        page = replace(
            parsed,
            items=(regular, regular, parsed.items[2], third),
        )

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720"),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda _page_index: page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "clean")
        self.assertEqual(result.valid_count, 3)
        self.assertEqual(
            tuple(item.notice_id for item in result.listings),
            ("9197", "9196", "9195"),
        )
        self.assertIsNotNone(result.checkpoint_update)

    def test_conflicting_duplicate_is_partial(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        parsed = adapter.parse_list_page(
            read_fixture("720-list-page-2.html"),
            page_index=1,
        )
        regular = parsed.items[1]
        page = replace(
            parsed,
            items=(regular, replace(regular, title="Conflicting synthetic title")),
        )

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720"),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda _page_index: page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "partial")
        self.assertEqual(result.stop_reason, "duplicate_listing_conflict")
        self.assertEqual(result.invalid_count, 1)
        self.assertEqual(result.valid_count, 1)
        self.assertIsNone(result.checkpoint_update)

    def test_confirmed_bootstrap_requires_three_ids_at_full_page_boundary(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        fetch_page, calls = self.fixture_fetcher(adapter)

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720", maximum_pages=1),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=fetch_page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "partial")
        self.assertEqual(result.stop_reason, "frontier_unavailable")
        self.assertEqual(calls, [1])
        self.assertIsNone(result.checkpoint_update)

    def test_incremental_maximum_pages_preserves_prior_frontier(self) -> None:
        checkpoint = stored_checkpoint(self.confirmed_bootstrap("720"))
        adapter = make_board_adapter("720", self.foundation)
        parsed = adapter.parse_list_page(
            read_fixture("720-list-page-1.html"),
            page_index=1,
        )
        rewritten = tuple(
            replace(
                item,
                pst_sn=str(int(item.pst_sn) + 100),
                detail_url=adapter.build_detail_url(str(int(item.pst_sn) + 100)),
            )
            for item in parsed.items
        )
        page = replace(parsed, items=rewritten)
        original_frontier = checkpoint.frontier_notice_ids

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720", maximum_pages=1),
            prior_checkpoint=checkpoint,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "partial")
        self.assertEqual(result.stop_reason, "maximum_pages_reached")
        self.assertIsNone(result.checkpoint_update)
        self.assertEqual(checkpoint.frontier_notice_ids, original_frontier)

    def test_maximum_non_pinned_notices_is_partial_without_checkpoint(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        fetch_page, _calls = self.fixture_fetcher(adapter)

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720", maximum_notices=1),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=fetch_page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "partial")
        self.assertEqual(result.stop_reason, "maximum_notices_reached")
        self.assertEqual(result.valid_count, 2)
        self.assertIsNone(result.checkpoint_update)

    def test_invalid_pagination_is_failed_before_rows_are_accepted(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        parsed = adapter.parse_list_page(
            read_fixture("720-list-page-1.html"),
            page_index=1,
        )
        page = replace(parsed, has_next_page=True, next_page_index=None)

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720"),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda _page_index: page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "failed")
        self.assertEqual(result.stop_reason, "pagination_invalid")
        self.assertEqual(result.listings, ())
        self.assertIsNone(result.checkpoint_update)

    def test_empty_first_page_is_failed_without_inferring_absence(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(read_fixture("list-empty.html"), page_index=1)

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720"),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda _page_index: page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "failed")
        self.assertEqual(result.stop_reason, "empty_first_page")
        self.assertEqual(result.listings, ())
        self.assertIsNone(result.checkpoint_update)

    def test_fetch_error_is_failed_and_preserves_prior_frontier(self) -> None:
        checkpoint = stored_checkpoint(self.confirmed_bootstrap("721"))
        adapter = make_board_adapter("721", self.foundation)
        original_frontier = checkpoint.frontier_notice_ids

        def failed_fetch(_page_index: int) -> ListPageResult:
            raise IncrementalCollectionError("list_fetch_failed")

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("721"),
            prior_checkpoint=checkpoint,
            confirm_bootstrap=False,
            fetch_page=failed_fetch,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "failed")
        self.assertEqual(result.stop_reason, "list_fetch_failed")
        self.assertEqual(result.failure_codes, ("list_fetch_failed",))
        self.assertIsNone(result.checkpoint_update)
        self.assertEqual(checkpoint.frontier_notice_ids, original_frontier)

    def test_repeated_pinned_row_does_not_duplicate_observation(self) -> None:
        result = self.confirmed_bootstrap("720")

        self.assertEqual(
            tuple(item.notice_id for item in result.listings).count("9200"),
            1,
        )

    def test_physical_request_count_is_reported_and_cannot_undercount(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        fetch_page, _calls = self.fixture_fetcher(adapter)

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720"),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=fetch_page,
            observed_at=OBSERVED_AT,
            physical_request_count=lambda: 4,
        )

        self.assertEqual(result.physical_request_count, 4)

        with self.assertRaises(IncrementalCollectionError) as raised:
            scan_notice_listing_pages(
                adapter=adapter,
                source_spec=source_spec("720"),
                prior_checkpoint=None,
                confirm_bootstrap=True,
                fetch_page=fetch_page,
                observed_at=OBSERVED_AT,
                physical_request_count=lambda: 1,
            )

        self.assertEqual(raised.exception.code, "listing_scanner_invalid")

    def test_bootstrap_requires_explicit_confirmation(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        fetch_page, calls = self.fixture_fetcher(adapter)

        with self.assertRaises(IncrementalCollectionError) as raised:
            scan_notice_listing_pages(
                adapter=adapter,
                source_spec=source_spec("720"),
                prior_checkpoint=None,
                confirm_bootstrap=False,
                fetch_page=fetch_page,
                observed_at=OBSERVED_AT,
            )

        self.assertEqual(raised.exception.code, "bootstrap_confirmation_required")
        self.assertEqual(calls, [])

    def test_scanner_has_no_detail_transport_or_detail_fields(self) -> None:
        detail_calls = 0

        def forbidden_detail_fetch(*_args: object, **_kwargs: object) -> object:
            nonlocal detail_calls
            detail_calls += 1
            raise AssertionError("list-only collection must not fetch a detail page")

        foundation = SimpleNamespace(
            BeautifulSoup=self.foundation.BeautifulSoup,
            parse_list_items=self.foundation.parse_list_items,
            extract_body_text=forbidden_detail_fetch,
            extract_attachments=forbidden_detail_fetch,
            extract_detail_published_at=forbidden_detail_fetch,
        )
        adapter = make_board_adapter("720", foundation)
        fetch_page, _calls = self.fixture_fetcher(adapter)
        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec("720"),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=fetch_page,
            observed_at=OBSERVED_AT,
        )

        parameters = inspect.signature(scan_notice_listing_pages).parameters
        fields = ListingScanResult.__dataclass_fields__
        self.assertNotIn("fetch_detail", parameters)
        self.assertNotIn("body", fields)
        self.assertNotIn("attachments", fields)
        self.assertEqual(detail_calls, 0)
        self.assertEqual(result.state, "clean")


if __name__ == "__main__":
    unittest.main()
