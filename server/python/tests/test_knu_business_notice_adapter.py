from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SERVER_ROOT = ROOT / "server/python"
PACKAGE_ROOT = ROOT / "packages/noticepilot-knu-crawler"
FIXTURES = Path(__file__).with_name("fixtures") / "knu_incremental"
sys.path.insert(0, str(SERVER_ROOT))
sys.path.insert(0, str(PACKAGE_ROOT))

import knu_public_bbs_adapters as adapters  # noqa: E402
from knu_incremental_contracts import (  # noqa: E402
    IncrementalCollectionError,
    IncrementalSourceSpec,
    ListItem,
    ListPageResult,
)
from knu_notice_listing_collection import scan_notice_listing_pages  # noqa: E402
from knu_published_notice_calendar_personal_refresh import (  # noqa: E402
    REFRESH_SOURCE_SPECS,
)
from knu_repeatable_ingestion import (  # noqa: E402
    HttpResponse,
    IngestionError,
    SourceNetworkClient,
)
from noticepilot_published_notice_calendar import (  # noqa: E402
    COLLECTION_CHECKPOINT_SCHEMA,
    ListingCollectionCheckpoint,
)


def load_foundation() -> object:
    path = PACKAGE_ROOT / "knu_crawler_probe.py"
    specification = importlib.util.spec_from_file_location(
        "test_knu_business_notice_foundation",
        path,
    )
    if specification is None or specification.loader is None:
        raise RuntimeError("foundation unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


class KnuBusinessNoticeAdapterTests(unittest.TestCase):
    def make_adapter(self):
        self.assertTrue(
            hasattr(adapters, "BUSINESS_NOTICE_BOARD_ID") and hasattr(
                adapters,
                "KnuBusinessNoticeAdapter",
            ),
            "business notice list adapter is missing",
        )
        return adapters.make_board_adapter(
            adapters.BUSINESS_NOTICE_BOARD_ID,
            load_foundation(),
        )

    def test_builds_fixed_list_urls_from_page_index(self) -> None:
        adapter = self.make_adapter()
        self.assertIsInstance(adapter, adapters.KnuBusinessNoticeAdapter)
        self.assertEqual(
            adapter.build_list_url(1, page_size=10),
            "https://biz.kangwon.ac.kr/biz/community/notice.do"
            "?mode=list&articleLimit=10&article.offset=0",
        )
        self.assertEqual(
            adapter.build_list_url(2, page_size=10),
            "https://biz.kangwon.ac.kr/biz/community/notice.do"
            "?mode=list&articleLimit=10&article.offset=10",
        )

    def test_parses_title_date_identity_and_repeating_pinned_rows_from_list_only(self) -> None:
        adapter = self.make_adapter()
        html = (FIXTURES / "biz-list-page-1.html").read_text(encoding="utf-8")
        page = adapter.parse_list_page(html, page_index=1)

        self.assertEqual(page.board_id, adapters.BUSINESS_NOTICE_BOARD_ID)
        self.assertEqual(page.page_index, 1)
        self.assertTrue(page.has_next_page)
        self.assertEqual(page.next_page_index, 2)
        self.assertEqual(len(page.items), 4)
        self.assertEqual(
            (
                page.items[0].pst_sn,
                page.items[0].title,
                page.items[0].published_at,
                page.items[0].pinned,
                page.items[0].campus_label,
            ),
            (
                "568909",
                "2026학년도 2학기 리더스 취업스터디 모집 안내",
                "2026-08-19",
                True,
                "춘천",
            ),
        )
        self.assertEqual(page.items[2].pst_sn, "569131")
        self.assertFalse(page.items[2].pinned)
        self.assertEqual(
            page.items[2].detail_url,
            "https://biz.kangwon.ac.kr/biz/community/notice.do"
            "?mode=view&articleNo=569131&article.offset=0&articleLimit=10",
        )

    def test_marks_page_diagnostic_when_a_notice_row_has_an_invalid_link(self) -> None:
        adapter = self.make_adapter()
        html = (FIXTURES / "biz-list-page-1.html").read_text(encoding="utf-8")
        malformed = html.replace(
            'href="?mode=view&amp;articleNo=568909',
            'href="https://example.com/biz/community/notice.do?mode=view'
            "&amp;articleNo=568909",
            1,
        )

        page = adapter.parse_list_page(malformed, page_index=1)

        self.assertEqual(page.diagnostics, ("invalid_rows",))

    def test_canonicalizes_current_page_offset_detail_links(self) -> None:
        adapter = self.make_adapter()
        html = (FIXTURES / "biz-list-page-2.html").read_text(encoding="utf-8")

        page = adapter.parse_list_page(html, page_index=2)

        self.assertEqual(page.diagnostics, ())
        self.assertEqual(
            tuple(item.pst_sn for item in page.items),
            ("568909", "568813", "569024", "569002"),
        )
        self.assertEqual(
            page.items[2].detail_url,
            "https://biz.kangwon.ac.kr/biz/community/notice.do"
            "?mode=view&articleNo=569024&article.offset=0&articleLimit=10",
        )

    def test_rejects_invalid_current_page_detail_offsets(self) -> None:
        adapter = self.make_adapter()
        html = (FIXTURES / "biz-list-page-2.html").read_text(encoding="utf-8")

        for invalid_offset in ("11", "-10", "１０"):
            with self.subTest(invalid_offset=invalid_offset):
                malformed = html.replace(
                    "articleNo=569024&amp;article.offset=10",
                    f"articleNo=569024&amp;article.offset={invalid_offset}",
                    1,
                )

                page = adapter.parse_list_page(malformed, page_index=2)

                self.assertEqual(page.diagnostics, ("invalid_rows",))
                self.assertNotIn(
                    "569024",
                    tuple(item.pst_sn for item in page.items),
                )

    def test_scanner_deduplicates_repeating_pinned_rows_and_builds_regular_frontier(self) -> None:
        adapter = self.make_adapter()
        pages = {
            page_index: adapter.parse_list_page(
                (FIXTURES / f"biz-list-page-{page_index}.html").read_text(
                    encoding="utf-8"
                ),
                page_index=page_index,
            )
            for page_index in (1, 2)
        }
        source = IncrementalSourceSpec(
            source_id="published-notice-biz-community",
            board_id=adapters.BUSINESS_NOTICE_BOARD_ID,
            mode="incremental",
            complete_list_snapshot=False,
            page_size=10,
            maximum_pages=2,
            maximum_notices=60,
            maximum_source_http_requests=8,
            frontier_window_size=3,
        )

        try:
            result = scan_notice_listing_pages(
                adapter=adapter,
                source_spec=source,
                prior_checkpoint=None,
                confirm_bootstrap=True,
                fetch_page=pages.__getitem__,
                observed_at="2026-08-24T00:00:00Z",
            )
        except IncrementalCollectionError as error:
            self.fail(f"business listing scanner is missing: {error.code}")

        self.assertEqual(result.state, "clean")
        self.assertEqual(result.page_count, 2)
        self.assertEqual(result.valid_count, 6)
        self.assertEqual(
            tuple(item.notice_id for item in result.listings),
            ("568909", "568813", "569131", "569129", "569024", "569002"),
        )
        self.assertEqual(
            result.checkpoint_update.next_frontier_notice_ids,
            ("569131", "569129", "569024"),
        )

    def test_personal_refresh_reaches_business_frontier_on_third_page(self) -> None:
        adapter = self.make_adapter()
        source = next(
            spec
            for spec in REFRESH_SOURCE_SPECS
            if spec.board_id == adapters.BUSINESS_NOTICE_BOARD_ID
        )

        def item(notice_id: str, position: int) -> ListItem:
            return ListItem(
                board_id=adapters.BUSINESS_NOTICE_BOARD_ID,
                pst_sn=notice_id,
                detail_url=adapter.build_detail_url(notice_id),
                title=f"Synthetic business notice {notice_id}",
                notice_no=notice_id,
                campus_label="춘천",
                author_label="경영학전공",
                published_at="2026-08-27",
                application_period_start=None,
                application_period_end=None,
                views="",
                pinned=False,
                parse_source="biz_community_notice_list",
                list_position=position,
            )

        pages = {
            1: ListPageResult(
                board_id=adapters.BUSINESS_NOTICE_BOARD_ID,
                page_index=1,
                items=tuple(item(str(570100 - index), index + 1) for index in range(10)),
                has_next_page=True,
                next_page_index=2,
                diagnostics=(),
            ),
            2: ListPageResult(
                board_id=adapters.BUSINESS_NOTICE_BOARD_ID,
                page_index=2,
                items=tuple(item(str(570090 - index), index + 1) for index in range(10)),
                has_next_page=True,
                next_page_index=3,
                diagnostics=(),
            ),
            3: ListPageResult(
                board_id=adapters.BUSINESS_NOTICE_BOARD_ID,
                page_index=3,
                items=tuple(
                    item(notice_id, index + 1)
                    for index, notice_id in enumerate(("569431", "569428", "569394"))
                ),
                has_next_page=True,
                next_page_index=4,
                diagnostics=(),
            ),
        }
        prior = ListingCollectionCheckpoint(
            schema_version=COLLECTION_CHECKPOINT_SCHEMA,
            institution_id="kangwon.ac.kr",
            board_id=adapters.BUSINESS_NOTICE_BOARD_ID,
            generation=48,
            bootstrap_completed=True,
            frontier_notice_ids=("569431", "569428", "569394"),
            last_clean_at="2026-08-26T13:31:21Z",
            updated_at="2026-08-26T13:31:21Z",
        )
        fetched_pages: list[int] = []

        def fetch_page(page_index: int) -> ListPageResult:
            fetched_pages.append(page_index)
            return pages[page_index]

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source,
            prior_checkpoint=prior,
            confirm_bootstrap=False,
            fetch_page=fetch_page,
            observed_at="2026-08-27T12:00:00Z",
        )

        self.assertEqual(result.state, "clean")
        self.assertEqual(result.stop_reason, "known_frontier_encountered")
        self.assertEqual(result.page_count, 3)
        self.assertEqual(fetched_pages, [1, 2, 3])

    def test_network_policy_allows_only_business_robots_and_offset_list_urls(self) -> None:
        adapter = self.make_adapter()
        source = IncrementalSourceSpec(
            source_id="published-notice-biz-community",
            board_id=adapters.BUSINESS_NOTICE_BOARD_ID,
            mode="incremental",
            complete_list_snapshot=False,
            page_size=10,
            maximum_pages=2,
            maximum_notices=60,
            maximum_source_http_requests=8,
            frontier_window_size=3,
        )
        targets: list[str] = []

        def transport(
            _url: str,
            hostname: str,
            _address: str,
            target: str,
        ) -> HttpResponse:
            self.assertEqual(hostname, "biz.kangwon.ac.kr")
            targets.append(target)
            if target == "/robots.txt":
                return HttpResponse(
                    200,
                    {"Content-Type": "text/plain; charset=utf-8"},
                    b"User-agent: *\nAllow: /\nDisallow: /_atta\n",
                )
            return HttpResponse(
                200,
                {"Content-Type": "text/html; charset=utf-8"},
                self.html.encode("utf-8"),
            )

        self.html = (FIXTURES / "biz-list-page-1.html").read_text(
            encoding="utf-8"
        )
        client = SourceNetworkClient(
            source=source,
            resolver=lambda _hostname: ["93.184.216.34"],
            transport=transport,
            sleep=lambda _seconds: None,
        )

        try:
            client.fetch("https://biz.kangwon.ac.kr/robots.txt", "robots")
            client.fetch(adapter.build_list_url(2), "list")
        except IngestionError as error:
            self.fail(f"business list network policy is missing: {error.code}")

        self.assertEqual(
            targets,
            [
                "/robots.txt",
                "/biz/community/notice.do"
                "?mode=list&articleLimit=10&article.offset=10",
            ],
        )
        with self.assertRaises(IngestionError) as raised:
            client.fetch(adapter.build_detail_url("569131"), "detail")
        self.assertEqual(raised.exception.code, "url_policy_rejected")


if __name__ == "__main__":
    unittest.main()
