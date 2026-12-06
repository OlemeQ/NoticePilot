from __future__ import annotations

import importlib.util
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "server/python"))
sys.path.insert(0, str(ROOT / "packages/noticepilot-knu-crawler"))

from knu_incremental_contracts import (  # noqa: E402
    IncrementalCollectionError,
    ListItem,
)
from knu_public_bbs_adapters import (  # noqa: E402
    listing_payload_from_item,
    make_board_adapter,
)
import knu_repeatable_ingestion as repeatable  # noqa: E402
from noticepilot_published_notice_calendar import (  # noqa: E402
    validate_notice_listing,
)


FIXTURES = Path(__file__).with_name("fixtures") / "knu_incremental"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def load_foundation() -> object:
    path = ROOT / "packages/noticepilot-knu-crawler/knu_crawler_probe.py"
    specification = importlib.util.spec_from_file_location("test_knu_foundation", path)
    if specification is None or specification.loader is None:
        raise RuntimeError("foundation unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


def public_resolver(_hostname: str) -> list[str]:
    return ["93.184.216.34"]


class ConfiguredBoardAdapterMetadataTests(unittest.TestCase):
    def test_configured_boards_expose_shared_labels_and_registry_categories(self) -> None:
        expected = {
            "504": ("일반공지", "general_notice"),
            "715": ("행사안내", "event"),
            "717": ("취업정보", "career"),
            "719": ("공모전", "competition"),
            "720": ("학사공지", "school_notice"),
            "721": ("장학공지", "scholarship"),
        }

        for board_id, metadata in expected.items():
            with self.subTest(board_id=board_id):
                try:
                    adapter = make_board_adapter(board_id, object())
                except IncrementalCollectionError as error:
                    self.fail(f"configured Board {board_id} was rejected: {error.code}")
                self.assertEqual((adapter.board_name, adapter.category), metadata)
                self.assertFalse(adapter.complete_list_snapshot)

    def test_new_board_adapter_rejects_mismatched_rows_without_mutation(self) -> None:
        for board_id in ("504", "715", "717", "719"):
            with self.subTest(board_id=board_id):
                adapter = make_board_adapter(board_id, object())
                item = ListItem(
                    board_id=board_id,
                    pst_sn="9001",
                    detail_url=(
                        "https://www.kangwon.ac.kr"
                        f"/ko/bbs/{board_id}/detail.do?pstSn=9002"
                    ),
                    title="Synthetic mismatched row",
                    notice_no="1",
                    campus_label="춘천",
                    author_label="학생지원",
                    published_at="2026-08-20",
                    application_period_start=None,
                    application_period_end=None,
                    views="0",
                    pinned=False,
                    parse_source="synthetic",
                    list_position=1,
                )
                before = item

                with self.assertRaises(IncrementalCollectionError) as raised:
                    listing_payload_from_item(
                        adapter,
                        item,
                        observed_at="2026-08-22T00:00:00Z",
                    )

                self.assertEqual(raised.exception.code, "adapter_invalid")
                self.assertEqual(item, before)


class KnuPublicBbsAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.foundation = load_foundation()

    def test_builds_exact_list_url_for_academic_board(self) -> None:
        adapter = make_board_adapter("720", self.foundation)

        self.assertEqual(
            adapter.build_list_url(2, page_size=10),
            "https://www.kangwon.ac.kr/ko/bbs/720/list.do?pageIndex=2&pageItm=10&searchGbn=0&searchOrderSort=0",
        )

    def test_builds_exact_detail_url_for_academic_board(self) -> None:
        adapter = make_board_adapter("720", self.foundation)

        self.assertEqual(
            adapter.build_detail_url("9199"),
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199",
        )

    def test_rejects_non_ascii_detail_identifier(self) -> None:
        adapter = make_board_adapter("720", self.foundation)

        with self.assertRaises(IncrementalCollectionError):
            adapter.build_detail_url("٩١٩٩")

    def test_parses_academic_list_items_and_next_page(self) -> None:
        adapter = make_board_adapter("720", self.foundation)

        page = adapter.parse_list_page(read_fixture("720-list-page-1.html"), page_index=1)

        self.assertEqual(tuple(item.pst_sn for item in page.items), ("9200", "9199", "9198"))
        self.assertEqual(page.next_page_index, 2)
        self.assertTrue(page.items[0].pinned)
        self.assertEqual(page.items[1].published_at, "2026-07-28")

    def test_projects_exact_notice_listing_payload_from_list_item(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(read_fixture("720-list-page-1.html"), page_index=1)

        payload = listing_payload_from_item(
            adapter,
            page.items[1],
            observed_at="2026-08-16T03:04:05Z",
        )

        self.assertEqual(
            payload,
            {
                "schemaVersion": "noticepilot.noticeListing.v0.2",
                "institutionId": "kangwon.ac.kr",
                "boardId": "720",
                "noticeId": "9199",
                "title": "Synthetic academic 9199",
                "campusLabel": "춘천",
                "publishedDate": "2026-07-28",
                "detailUrl": (
                    "https://www.kangwon.ac.kr"
                    "/ko/bbs/720/detail.do?pstSn=9199"
                ),
                "observedAt": "2026-08-16T03:04:05Z",
            },
        )

    def test_requires_listing_observed_at_as_keyword_only(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(read_fixture("720-list-page-1.html"), page_index=1)

        with self.assertRaises(TypeError):
            listing_payload_from_item(
                adapter,
                page.items[1],
                "2026-08-16T03:04:05Z",  # type: ignore[misc]
            )

    def test_rejects_noncanonical_or_mismatched_listing_items(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(read_fixture("720-list-page-1.html"), page_index=1)
        item = page.items[1]
        invalid_items = {
            "missing published date": replace(item, published_at=None),
            "item board mismatch": replace(item, board_id="721"),
            "identifier mismatch": replace(
                item,
                detail_url=(
                    "https://www.kangwon.ac.kr"
                    "/ko/bbs/720/detail.do?pstSn=9198"
                ),
            ),
            "external link": replace(
                item,
                detail_url="https://example.invalid/ko/bbs/720/detail.do?pstSn=9199",
            ),
            "wrong board": replace(
                item,
                detail_url=(
                    "https://www.kangwon.ac.kr"
                    "/ko/bbs/721/detail.do?pstSn=9199"
                ),
            ),
            "unsafe scheme": replace(
                item,
                detail_url=(
                    "http://www.kangwon.ac.kr"
                    "/ko/bbs/720/detail.do?pstSn=9199"
                ),
            ),
            "duplicate identifier query": replace(
                item,
                detail_url=(
                    "https://www.kangwon.ac.kr/ko/bbs/720/detail.do"
                    "?pstSn=9199&pstSn=9199"
                ),
            ),
            "extra query": replace(
                item,
                detail_url=(
                    "https://www.kangwon.ac.kr/ko/bbs/720/detail.do"
                    "?pstSn=9199&pageIndex=1"
                ),
            ),
        }

        for label, invalid_item in invalid_items.items():
            with self.subTest(label=label):
                with self.assertRaises(IncrementalCollectionError) as raised:
                    listing_payload_from_item(
                        adapter,
                        invalid_item,
                        observed_at="2026-08-16T03:04:05Z",
                    )

                self.assertEqual(raised.exception.code, "adapter_invalid")

    def test_canonicalizes_safe_multifield_detail_query(self) -> None:
        adapter = make_board_adapter("720", self.foundation)

        page = adapter.parse_list_page(
            read_fixture("720-list-multifield-detail-query.html"),
            page_index=1,
        )
        item = next(value for value in page.items if value.pst_sn == "9300")

        self.assertEqual(
            item.detail_url,
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9300",
        )
        self.assertEqual(
            item.detail_url,
            adapter.build_detail_url(item.pst_sn),
        )
        self.assertNotIn("syntheticView", item.detail_url)
        self.assertNotIn("pageIndex", item.detail_url)

    def test_canonicalized_detail_url_passes_strict_policy(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(
            read_fixture("720-list-multifield-detail-query.html"),
            page_index=1,
        )
        item = next(value for value in page.items if value.pst_sn == "9300")
        source = SimpleNamespace(board_id="720")

        try:
            hostname, address, target = repeatable._validate_source_url(
                item.detail_url,
                "detail",
                source,
                public_resolver,
            )
        except repeatable.IngestionError as error:
            self.fail(f"canonical detail URL was rejected: {error.code}")

        self.assertEqual(hostname, "www.kangwon.ac.kr")
        self.assertEqual(address, "93.184.216.34")
        self.assertEqual(
            target,
            "/ko/bbs/720/detail.do?pstSn=9300",
        )

    def test_preserves_duplicate_pstsn_query_for_strict_rejection(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(
            read_fixture("720-list-multifield-detail-query.html"),
            page_index=1,
        )
        item = next(value for value in page.items if value.pst_sn == "9301")
        parsed = urlparse(item.detail_url)
        values = parse_qs(parsed.query).get("pstSn", [])

        self.assertEqual(values, ["9301", "9302"])
        self.assertNotEqual(
            item.detail_url,
            adapter.build_detail_url(item.pst_sn),
        )

        with self.assertRaises(repeatable.IngestionError) as raised:
            repeatable._validate_source_url(
                item.detail_url,
                "detail",
                SimpleNamespace(board_id="720"),
                public_resolver,
            )

        self.assertEqual(
            raised.exception.code,
            "url_policy_rejected",
        )

    def test_preserves_foreign_host_for_strict_rejection(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(
            read_fixture("720-list-multifield-detail-query.html"),
            page_index=1,
        )
        item = next(value for value in page.items if value.pst_sn == "9303")

        self.assertEqual(
            urlparse(item.detail_url).hostname,
            "example.invalid",
        )
        self.assertNotEqual(
            item.detail_url,
            adapter.build_detail_url(item.pst_sn),
        )

        resolver_calls = 0

        def forbidden_resolver(_hostname: str) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            raise AssertionError(
                "resolver must not be called for a foreign host"
            )

        with self.assertRaises(repeatable.IngestionError) as raised:
            repeatable._validate_source_url(
                item.detail_url,
                "detail",
                SimpleNamespace(board_id="720"),
                forbidden_resolver,
            )

        self.assertEqual(
            raised.exception.code,
            "url_policy_rejected",
        )
        self.assertEqual(resolver_calls, 0)

    def test_rejects_parser_identifier_mismatch(self) -> None:
        foundation_item = SimpleNamespace(
            pst_sn="9400",
            url=(
                "https://www.kangwon.ac.kr"
                "/ko/bbs/720/detail.do?pstSn=9401"
            ),
            title="Synthetic mismatch",
            notice_no="1",
            campus=None,
            author=None,
            published_at="2026-07-30",
            application_period_start=None,
            application_period_end=None,
            views="0",
            is_pinned=False,
            parse_source="synthetic_mismatch",
        )
        fake_foundation = SimpleNamespace(
            BeautifulSoup=self.foundation.BeautifulSoup,
            parse_list_items=lambda _html, _base_url, _board_id: (
                [foundation_item],
                True,
                False,
            ),
        )
        adapter = make_board_adapter("720", fake_foundation)

        with self.assertRaises(IncrementalCollectionError) as raised:
            adapter.parse_list_page(
                "<html><body></body></html>",
                page_index=1,
            )

        self.assertEqual(
            raised.exception.code,
            "adapter_invalid",
        )

    def test_exposes_scholarship_board_category_metadata(self) -> None:
        adapter = make_board_adapter("721", self.foundation)

        self.assertEqual(adapter.category, "scholarship")
        self.assertEqual(adapter.board_name, "장학공지")
        self.assertFalse(adapter.complete_list_snapshot)

    def test_configured_boards_use_shared_labels_registry_categories_and_list_only_projection(self) -> None:
        expected = {
            "504": ("일반공지", "general_notice", "5099"),
            "715": ("행사안내", "event", "7199"),
            "717": ("취업정보", "career", "7299"),
            "719": ("공모전", "competition", "7399"),
            "720": ("학사공지", "school_notice", "9199"),
            "721": ("장학공지", "scholarship", "8199"),
        }

        for board_id, (label, category, notice_id) in expected.items():
            with self.subTest(board_id=board_id):
                try:
                    adapter = make_board_adapter(board_id, self.foundation)
                except IncrementalCollectionError as error:
                    self.fail(f"configured Board {board_id} was rejected: {error.code}")
                page = adapter.parse_list_page(
                    read_fixture(f"{board_id}-list-page-1.html"),
                    page_index=1,
                )
                item = next(value for value in page.items if value.pst_sn == notice_id)
                before = item
                payload = listing_payload_from_item(
                    adapter,
                    item,
                    observed_at="2026-08-22T00:00:00Z",
                )
                listing = validate_notice_listing(payload)

                self.assertEqual(adapter.board_name, label)
                self.assertEqual(adapter.category, category)
                self.assertFalse(adapter.complete_list_snapshot)
                self.assertEqual(listing.board_id, board_id)
                self.assertEqual(listing.notice_id, notice_id)
                self.assertEqual(item, before)
                self.assertTrue(page.has_next_page)
                self.assertEqual(page.next_page_index, 2)

    def test_rejects_excluded_alias_and_unknown_boards(self) -> None:
        for board_id in ("716", "718", "722", "723", "750", "999"):
            with self.subTest(board_id=board_id):
                with self.assertRaises(IncrementalCollectionError) as raised:
                    make_board_adapter(board_id, self.foundation)
                self.assertEqual(raised.exception.code, "adapter_invalid")

    def test_parses_empty_list_without_next_page(self) -> None:
        adapter = make_board_adapter("720", self.foundation)

        page = adapter.parse_list_page(read_fixture("list-empty.html"), page_index=1)

        self.assertEqual(page.items, ())
        self.assertFalse(page.has_next_page)
        self.assertIsNone(page.next_page_index)

    def test_resolves_query_only_pagination_against_current_list_page(self) -> None:
        adapter = make_board_adapter("721", self.foundation)
        html = """
            <html><body><nav class="pagination">
              <a href="?pageIndex=2&amp;pageItm=10&amp;searchGbn=0&amp;searchOrderSort=0">2</a>
            </nav></body></html>
        """

        page = adapter.parse_list_page(html, page_index=1)

        self.assertTrue(page.has_next_page)
        self.assertEqual(page.next_page_index, 2)

    def test_accepts_next_page_with_additional_forward_and_last_page_links(self) -> None:
        adapter = make_board_adapter("504", self.foundation)
        html = """
            <html><body><nav class="pagination">
              <a href="?pageIndex=1&amp;pageItm=10&amp;searchGbn=0&amp;searchOrderSort=0">1</a>
              <a href="?pageIndex=2&amp;pageItm=10&amp;searchGbn=0&amp;searchOrderSort=0">2</a>
              <a href="?pageIndex=3&amp;pageItm=10&amp;searchGbn=0&amp;searchOrderSort=0">3</a>
              <a href="?pageIndex=1077&amp;pageItm=10&amp;searchGbn=0&amp;searchOrderSort=0">마지막</a>
            </nav></body></html>
        """

        page = adapter.parse_list_page(html, page_index=1)

        self.assertTrue(page.has_next_page)
        self.assertEqual(page.next_page_index, 2)

    def test_rejects_skipped_forward_pagination(self) -> None:
        adapter = make_board_adapter("504", self.foundation)
        html = """
            <html><body><nav class="pagination">
              <a href="?pageIndex=3&amp;pageItm=10&amp;searchGbn=0&amp;searchOrderSort=0">3</a>
            </nav></body></html>
        """

        with self.assertRaises(IncrementalCollectionError) as raised:
            adapter.parse_list_page(html, page_index=1)

        self.assertEqual(raised.exception.code, "pagination_invalid")

    def test_rejects_malformed_or_mismatched_pagination_query(self) -> None:
        adapter = make_board_adapter("504", self.foundation)
        unsafe_hrefs = (
            "?pageIndex=next&pageItm=10&searchGbn=0&searchOrderSort=0",
            "?pageIndex=2&pageItm=20&searchGbn=0&searchOrderSort=0",
            "?pageIndex=2&pageItm=10&searchGbn=1&searchOrderSort=0",
            "?pageIndex=2&pageItm=10&searchGbn=0&searchOrderSort=1",
            "?pageIndex=2&pageItm=10&searchGbn=0&searchOrderSort=0&extra=1",
        )

        for href in unsafe_hrefs:
            with self.subTest(href=href):
                html = (
                    '<html><body><nav class="pagination">'
                    f'<a href="{href}">2</a>'
                    "</nav></body></html>"
                )

                with self.assertRaises(IncrementalCollectionError) as raised:
                    adapter.parse_list_page(html, page_index=1)

                self.assertEqual(raised.exception.code, "pagination_invalid")

    def test_rejects_pagination_outside_trusted_list_origin(self) -> None:
        adapter = make_board_adapter("721", self.foundation)
        unsafe_hrefs = (
            "http://www.kangwon.ac.kr/ko/bbs/721/list.do?pageIndex=2",
            "https://example.invalid/ko/bbs/721/list.do?pageIndex=2",
            "https://user@www.kangwon.ac.kr/ko/bbs/721/list.do?pageIndex=2",
            "https://www.kangwon.ac.kr:444/ko/bbs/721/list.do?pageIndex=2",
            "https://www.kangwon.ac.kr:invalid/ko/bbs/721/list.do?pageIndex=2",
            "https://www.kangwon.ac.kr/ko/bbs/721/list.do?pageIndex=2#fragment",
            "https://www.kangwon.ac.kr/ko/bbs/720/list.do?pageIndex=2",
        )

        for href in unsafe_hrefs:
            with self.subTest(href=href):
                html = (
                    '<html><body><nav class="pagination">'
                    f'<a href="{href}">2</a>'
                    "</nav></body></html>"
                )

                with self.assertRaises(IncrementalCollectionError) as raised:
                    adapter.parse_list_page(html, page_index=1)
                self.assertEqual(raised.exception.code, "pagination_invalid")

    def test_rejects_backward_pagination(self) -> None:
        adapter = make_board_adapter("720", self.foundation)

        with self.assertRaises(IncrementalCollectionError):
            adapter.parse_list_page(read_fixture("list-malformed-pagination.html"), page_index=2)

    def test_rejects_equal_pagination(self) -> None:
        adapter = make_board_adapter("720", self.foundation)

        with self.assertRaises(IncrementalCollectionError):
            adapter.parse_list_page(read_fixture("list-malformed-pagination.html"), page_index=1)

    def test_extracts_detail_body_and_metadata_only_attachment(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(read_fixture("720-list-page-1.html"), page_index=1)

        detail = adapter.parse_detail_html(read_fixture("720-detail.html"), item=page.items[1])

        self.assertEqual(detail.body_text, "Synthetic academic notice body for adapter coverage.")
        self.assertEqual(detail.published_at_override, "2026-07-28")
        self.assertEqual(len(detail.attachments), 1)
        self.assertEqual(detail.attachments[0]["status"], "metadata_only")
        self.assertFalse(detail.attachments[0]["downloaded"])
        self.assertEqual(detail.attachments[0]["display_name"], "synthetic-720.pdf")

    def test_requires_detail_item_as_keyword_only(self) -> None:
        adapter = make_board_adapter("720", self.foundation)
        page = adapter.parse_list_page(read_fixture("720-list-page-1.html"), page_index=1)

        with self.assertRaises(TypeError):
            adapter.parse_detail_html(read_fixture("720-detail.html"), page.items[1])

    def test_extracts_scholarship_detail_from_its_board(self) -> None:
        adapter = make_board_adapter("721", self.foundation)
        page = adapter.parse_list_page(read_fixture("721-list-page-1.html"), page_index=1)

        detail = adapter.parse_detail_html(read_fixture("721-detail.html"), item=page.items[1])

        self.assertEqual(detail.body_text, "Synthetic scholarship notice body for adapter coverage.")
        self.assertEqual(detail.attachments[0]["display_name"], "synthetic-721.pdf")


if __name__ == "__main__":
    unittest.main()
