from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlparse


ROOT = Path(__file__).resolve().parents[3]
SERVER_ROOT = ROOT / "server/python"
PACKAGE_ROOT = ROOT / "packages/noticepilot-knu-crawler"
sys.path.insert(0, str(SERVER_ROOT))
sys.path.insert(0, str(PACKAGE_ROOT))

from knu_incremental_contracts import (  # noqa: E402
    IncrementalCollectionError,
    IncrementalSourceSpec,
)
from knu_public_bbs_adapters import (  # noqa: E402
    KnuPublicBbsAdapter,
    make_board_adapter,
)
from knu_published_notice_calendar_operator import (  # noqa: E402
    PublishedNoticeOperatorError,
    refresh_published_notice_boards,
    render_last_verified_published_notice_feed,
)
from knu_repeatable_ingestion import (  # noqa: E402
    HttpResponse,
    SourceNetworkClient,
)
from noticepilot_published_notice_calendar import (  # noqa: E402
    AUTHORIZED_INSTITUTION_ID,
    COLLECTION_CHECKPOINT_SCHEMA,
    ListingCollectionCheckpoint,
    PublishedNoticeCalendarEntry,
    project_notice_listing,
    transition_published_notice_entry,
)
from persistence.postgres_published_notice_calendar_store import (  # noqa: E402
    PublishedNoticeCalendarStoreError,
    PublishedNoticePersistResult,
)


FIXTURES = Path(__file__).with_name("fixtures") / "knu_incremental"
FIRST_OBSERVED_AT = "2026-08-16T03:04:05Z"
SECOND_OBSERVED_AT = "2026-08-17T03:04:05Z"
CALENDAR_NAME = "NoticePilot 게시 공지"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def load_foundation() -> object:
    path = PACKAGE_ROOT / "knu_crawler_probe.py"
    specification = importlib.util.spec_from_file_location(
        "test_knu_published_notice_operator_foundation",
        path,
    )
    if specification is None or specification.loader is None:
        raise RuntimeError("foundation unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


def source_specs() -> tuple[IncrementalSourceSpec, ...]:
    return tuple(
        IncrementalSourceSpec(
            source_id=f"published-notice-{board_id}",
            board_id=board_id,
            mode="incremental",
            complete_list_snapshot=False,
            page_size=10,
            maximum_pages=2,
            maximum_notices=20,
            maximum_source_http_requests=8,
            frontier_window_size=3,
        )
        for board_id in ("720", "721")
    )


class InMemoryPublishedNoticeStore:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str, str], PublishedNoticeCalendarEntry] = {}
        self.checkpoints: dict[str, ListingCollectionCheckpoint] = {}
        self.applied_checkpoint_updates: list[tuple[str, object]] = []
        self.load_failure: Exception | None = None
        self.apply_failure: Exception | None = None

    def load_checkpoint(
        self,
        institution_id: str,
        board_id: str,
    ) -> ListingCollectionCheckpoint | None:
        if self.load_failure is not None:
            raise self.load_failure
        if institution_id != AUTHORIZED_INSTITUTION_ID:
            raise AssertionError("unexpected institution")
        return self.checkpoints.get(board_id)

    def apply_observations(
        self,
        *,
        institution_id: str,
        board_id: str,
        listings: tuple[object, ...],
        checkpoint_update: object,
    ) -> PublishedNoticePersistResult:
        if self.apply_failure is not None:
            raise self.apply_failure
        scope_ids = {
            identity[2]
            for identity in self.entries
            if identity[:2] == (institution_id, board_id)
        }
        incoming_ids = {listing.notice_id for listing in listings}
        counts = {
            "inserted": 0,
            "updated": 0,
            "unchanged": 0,
            "stale": 0,
            "conflicts": 0,
        }
        for listing in listings:
            projection = project_notice_listing(listing)
            identity = (
                projection.institution_id,
                projection.board_id,
                projection.notice_id,
            )
            transition = transition_published_notice_entry(
                self.entries.get(identity),
                projection,
            )
            key = "conflicts" if transition.state == "conflict" else transition.state
            counts[key] += 1
            if transition.state not in {"stale", "conflict"}:
                self.entries[identity] = transition.entry

        checkpoint_advanced = False
        if checkpoint_update is not None:
            current = self.checkpoints.get(board_id)
            if current is None:
                if checkpoint_update.expected_generation is not None:
                    raise AssertionError("unexpected checkpoint generation")
                generation = 1
            else:
                if checkpoint_update.expected_generation != current.generation:
                    raise AssertionError("unexpected checkpoint generation")
                generation = current.generation + 1
            self.checkpoints[board_id] = ListingCollectionCheckpoint(
                schema_version=COLLECTION_CHECKPOINT_SCHEMA,
                institution_id=institution_id,
                board_id=board_id,
                generation=generation,
                bootstrap_completed=True,
                frontier_notice_ids=checkpoint_update.next_frontier_notice_ids,
                last_clean_at=checkpoint_update.observed_at,
                updated_at=checkpoint_update.observed_at,
            )
            checkpoint_advanced = True
        self.applied_checkpoint_updates.append((board_id, checkpoint_update))
        return PublishedNoticePersistResult(
            inserted=counts["inserted"],
            updated=counts["updated"],
            unchanged=counts["unchanged"],
            stale=counts["stale"],
            conflicts=counts["conflicts"],
            preserved=len(scope_ids - incoming_ids),
            checkpoint_advanced=checkpoint_advanced,
        )

    def apply_observation_batch(
        self,
        *,
        observations: tuple[object, ...],
    ) -> tuple[PublishedNoticePersistResult, ...]:
        entries_before = self.entries.copy()
        checkpoints_before = self.checkpoints.copy()
        updates_before = list(self.applied_checkpoint_updates)
        try:
            return tuple(
                self.apply_observations(
                    institution_id=item.institution_id,
                    board_id=item.board_id,
                    listings=item.listings,
                    checkpoint_update=item.checkpoint_update,
                )
                for item in observations
            )
        except Exception:
            self.entries = entries_before
            self.checkpoints = checkpoints_before
            self.applied_checkpoint_updates = updates_before
            raise

    def list_entries(
        self,
        institution_id: str,
        board_ids: tuple[str, ...],
    ) -> tuple[PublishedNoticeCalendarEntry, ...]:
        return tuple(
            sorted(
                (
                    entry
                    for identity, entry in self.entries.items()
                    if identity[0] == institution_id and identity[1] in board_ids
                ),
                key=lambda entry: (
                    entry.start_date,
                    entry.uid,
                    entry.institution_id,
                    entry.board_id,
                    entry.notice_id,
                ),
            )
        )


class FixtureTransport:
    def __init__(
        self,
        *,
        pages: dict[tuple[str, int], str] | None = None,
        redirect_retry: tuple[str, int] | None = None,
        fail_page: tuple[str, int] | None = None,
        fail_robots: bool = False,
    ) -> None:
        self.pages = pages or {
            (board_id, page_index): read_fixture(
                f"{board_id}-list-page-{page_index}.html"
            )
            for board_id in ("720", "721")
            for page_index in (1, 2)
        }
        self.redirect_retry = redirect_retry
        self.fail_page = fail_page
        self.fail_robots = fail_robots
        self.calls: list[str] = []
        self.attempts: dict[tuple[str, int], int] = {}

    def __call__(
        self,
        url: str,
        _hostname: str,
        _address: str,
        target: str,
    ) -> HttpResponse:
        self.calls.append(target)
        parsed = urlparse(url)
        if parsed.path == "/robots.txt":
            if self.fail_robots:
                return HttpResponse(503, {"Content-Type": "text/plain"}, b"")
            return HttpResponse(
                200,
                {"Content-Type": "text/plain; charset=utf-8"},
                b"User-agent: *\nAllow: /\n",
            )
        if parsed.path.endswith("/detail.do"):
            raise AssertionError("detail transport must never be requested")
        if not parsed.path.endswith("/list.do"):
            raise AssertionError(f"unexpected non-list path: {parsed.path}")
        parts = parsed.path.split("/")
        board_id = parts[3]
        page_values = parse_qs(parsed.query).get("pageIndex", [])
        if len(page_values) != 1:
            raise AssertionError("missing page index")
        key = (board_id, int(page_values[0]))
        attempt = self.attempts.get(key, 0) + 1
        self.attempts[key] = attempt
        if key == self.fail_page:
            return HttpResponse(503, {"Content-Type": "text/html"}, b"")
        if key == self.redirect_retry and attempt == 1:
            return HttpResponse(
                302,
                {"Content-Type": "text/html", "Location": url},
                b"",
            )
        if key == self.redirect_retry and attempt == 2:
            return HttpResponse(503, {"Content-Type": "text/html"}, b"")
        return HttpResponse(
            200,
            {"Content-Type": "text/html; charset=utf-8"},
            self.pages[key].encode("utf-8"),
        )


class CorrectedLinkAdapter(KnuPublicBbsAdapter):
    def build_detail_url(self, pst_sn: str) -> str:
        original = super().build_detail_url(pst_sn)
        if pst_sn == "9199":
            return original.replace("www.kangwon.ac.kr", "kangwon.ac.kr")
        return original


class HostileFailureCodeAdapter(KnuPublicBbsAdapter):
    def parse_list_page(self, html: str, *, page_index: int):
        raise IncrementalCollectionError("notice_9199_private_path")


class WidenedNetworkClient(SourceNetworkClient):
    def _validate(
        self,
        url: str,
        kind: str,
        expected_list_page: int | None = None,
    ) -> tuple[str, str, str]:
        parsed = urlparse(url)
        return "www.kangwon.ac.kr", "93.184.216.34", parsed.path


class PublishedNoticeOperatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.foundation = load_foundation()

    def _adapter_factory(self, board_id: str) -> KnuPublicBbsAdapter:
        return make_board_adapter(board_id, self.foundation)

    def _network_factory(
        self,
        transport: FixtureTransport,
        budget_ids: list[int] | None = None,
    ):
        def factory(source_spec: IncrementalSourceSpec, request_budget: object):
            if budget_ids is not None:
                budget_ids.append(id(request_budget))
            return SourceNetworkClient(
                source=source_spec,
                resolver=lambda _hostname: ["93.184.216.34"],
                transport=transport,
                sleep=lambda _seconds: None,
                request_budget=request_budget,
            )

        return factory

    def _refresh(
        self,
        store: InMemoryPublishedNoticeStore,
        transport: FixtureTransport,
        *,
        observed_at: str = FIRST_OBSERVED_AT,
        confirm_bootstrap: bool = True,
        adapter_factory=None,
        budget_ids: list[int] | None = None,
    ):
        return refresh_published_notice_boards(
            source_specs=source_specs(),
            adapter_factory=adapter_factory or self._adapter_factory,
            network_factory=self._network_factory(transport, budget_ids),
            store=store,
            observed_at=observed_at,
            confirm_bootstrap=confirm_bootstrap,
        )

    def test_clean_two_board_refresh_shares_budget_and_is_idempotent(self) -> None:
        store = InMemoryPublishedNoticeStore()
        budget_ids: list[int] = []
        first_transport = FixtureTransport(redirect_retry=("720", 1))

        first = self._refresh(store, first_transport, budget_ids=budget_ids)

        self.assertEqual(first.state, "clean")
        self.assertEqual(first.page_count, 4)
        self.assertEqual(first.physical_request_count, 8)
        self.assertEqual(first.inserted_count, 10)
        self.assertEqual(len(store.entries), 10)
        self.assertEqual(set(store.checkpoints), {"720", "721"})
        self.assertEqual(len(set(budget_ids)), 1)
        non_robots_paths = [
            urlparse(target).path
            for target in first_transport.calls
            if urlparse(target).path != "/robots.txt"
        ]
        self.assertTrue(non_robots_paths)
        self.assertTrue(all(path.endswith("/list.do") for path in non_robots_paths))

        second = self._refresh(
            store,
            FixtureTransport(),
            observed_at=SECOND_OBSERVED_AT,
            confirm_bootstrap=False,
        )

        self.assertEqual(second.state, "clean")
        self.assertEqual(second.inserted_count, 0)
        self.assertEqual(second.updated_count, 0)
        self.assertEqual(second.unchanged_count, 10)
        self.assertEqual(len(store.entries), 10)
        self.assertTrue(all(entry.sequence == 0 for entry in store.entries.values()))

    def test_title_date_and_link_correction_keeps_uid_and_increments_once(self) -> None:
        store = InMemoryPublishedNoticeStore()
        self._refresh(store, FixtureTransport())
        identity = (AUTHORIZED_INSTITUTION_ID, "720", "9199")
        before = store.entries[identity]
        pages = FixtureTransport().pages
        pages[("720", 1)] = (
            pages[("720", 1)]
            .replace("Synthetic academic 9199", "Corrected academic 9199")
            .replace("2026.07.28", "2026.07.30", 1)
        )

        def corrected_factory(board_id: str) -> KnuPublicBbsAdapter:
            original = make_board_adapter(board_id, self.foundation)
            if board_id != "720":
                return original
            return CorrectedLinkAdapter(
                original.board_id,
                original.board_name,
                original.category,
                original.complete_list_snapshot,
                original.foundation,
            )

        report = self._refresh(
            store,
            FixtureTransport(pages=pages),
            observed_at=SECOND_OBSERVED_AT,
            confirm_bootstrap=False,
            adapter_factory=corrected_factory,
        )

        after = store.entries[identity]
        self.assertEqual(report.updated_count, 1)
        self.assertEqual(after.uid, before.uid)
        self.assertEqual(after.sequence, 1)
        self.assertEqual(after.summary, "Corrected academic 9199")
        self.assertEqual(after.start_date, "2026-07-30")
        self.assertEqual(
            after.source_url,
            "https://kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199",
        )

    def test_later_absence_preserves_entry_in_durable_ics(self) -> None:
        store = InMemoryPublishedNoticeStore()
        self._refresh(store, FixtureTransport())
        before = render_last_verified_published_notice_feed(
            store=store,
            institution_id=AUTHORIZED_INSTITUTION_ID,
            board_ids=("720", "721"),
            calendar_name=CALENDAR_NAME,
        )
        pages = FixtureTransport().pages
        missing_row = (
            '<tr><td>9198</td><td>삼척</td><td><a href="/ko/bbs/720/detail.do?pstSn=9198">'
            "Synthetic academic 9198</a></td><td>학사지원</td><td>2026.07.27</td><td>3</td></tr>\n"
        )
        pages[("720", 1)] = pages[("720", 1)].replace(missing_row, "")

        report = self._refresh(
            store,
            FixtureTransport(pages=pages),
            observed_at=SECOND_OBSERVED_AT,
            confirm_bootstrap=False,
        )
        after = render_last_verified_published_notice_feed(
            store=store,
            institution_id=AUTHORIZED_INSTITUTION_ID,
            board_ids=("720", "721"),
            calendar_name=CALENDAR_NAME,
        )

        self.assertEqual(report.inserted_count, 0)
        self.assertIn(b"pstSn=9198", before)
        self.assertIn(b"pstSn=9198", after)
        self.assertEqual(len(store.entries), 10)

    def test_partial_board_blocks_all_rows_and_checkpoint_advances(self) -> None:
        store = InMemoryPublishedNoticeStore()

        report = self._refresh(
            store,
            FixtureTransport(fail_page=("721", 2)),
        )

        boards = {item.board_id: item for item in report.boards}
        self.assertEqual(report.state, "partial")
        self.assertEqual(boards["720"].state, "clean")
        self.assertEqual(boards["721"].state, "partial")
        self.assertEqual(boards["721"].valid_count, 3)
        self.assertEqual(report.inserted_count, 0)
        self.assertEqual(boards["721"].inserted_count, 0)
        self.assertFalse(boards["721"].checkpoint_advanced)
        self.assertEqual(store.entries, {})
        self.assertEqual(store.checkpoints, {})
        self.assertEqual(store.applied_checkpoint_updates, [])

    def test_total_refresh_failure_keeps_last_good_feed_byte_identical(self) -> None:
        store = InMemoryPublishedNoticeStore()
        self._refresh(store, FixtureTransport())
        before = render_last_verified_published_notice_feed(
            store=store,
            institution_id=AUTHORIZED_INSTITUTION_ID,
            board_ids=("720", "721"),
            calendar_name=CALENDAR_NAME,
        )

        report = self._refresh(
            store,
            FixtureTransport(fail_robots=True),
            observed_at=SECOND_OBSERVED_AT,
            confirm_bootstrap=False,
        )
        after = render_last_verified_published_notice_feed(
            store=store,
            institution_id=AUTHORIZED_INSTITUTION_ID,
            board_ids=("720", "721"),
            calendar_name=CALENDAR_NAME,
        )

        self.assertEqual(report.state, "failed")
        self.assertEqual(before, after)
        self.assertEqual(len(store.entries), 10)

    def test_report_json_redacts_source_and_store_details(self) -> None:
        store = InMemoryPublishedNoticeStore()
        store.load_failure = RuntimeError(
            "Sensitive title 9199 https://secret.invalid /private/operator "
            "postgresql://user:password@database/internal"
        )

        report = self._refresh(store, FixtureTransport())
        encoded = report.to_json()
        decoded = json.loads(encoded)

        self.assertEqual(decoded["state"], "failed")
        self.assertEqual(
            [board["failureCodes"] for board in decoded["boards"]],
            [["store_unavailable"], ["store_unavailable"]],
        )
        for forbidden in (
            "Sensitive title",
            "9199",
            "https://",
            "/private/",
            "Traceback",
            "postgresql://",
            "password",
        ):
            self.assertNotIn(forbidden, encoded)

    def test_store_failure_keeps_completed_scan_counts_but_no_transient_rows(self) -> None:
        store = InMemoryPublishedNoticeStore()
        store.apply_failure = PublishedNoticeCalendarStoreError(
            "postgresql://user:password@database/private/title/9199"
        )

        report = self._refresh(store, FixtureTransport())
        encoded = report.to_json()

        self.assertEqual(report.state, "failed")
        self.assertEqual(report.page_count, 4)
        self.assertEqual(report.physical_request_count, 6)
        self.assertEqual(report.valid_count, 10)
        self.assertEqual(report.inserted_count, 0)
        self.assertEqual(store.entries, {})
        self.assertEqual(
            [board.failure_codes for board in report.boards],
            [("store_unavailable",), ("store_unavailable",)],
        )
        self.assertNotIn("postgresql://", encoded)
        self.assertNotIn("9199", encoded)

    def test_report_redacts_untrusted_collection_failure_code(self) -> None:
        store = InMemoryPublishedNoticeStore()

        def hostile_factory(board_id: str) -> KnuPublicBbsAdapter:
            original = make_board_adapter(board_id, self.foundation)
            return HostileFailureCodeAdapter(
                original.board_id,
                original.board_name,
                original.category,
                original.complete_list_snapshot,
                original.foundation,
            )

        report = self._refresh(
            store,
            FixtureTransport(),
            adapter_factory=hostile_factory,
        )
        encoded = report.to_json()

        self.assertEqual(
            [board.failure_codes for board in report.boards],
            [("collection_failed",), ("collection_failed",)],
        )
        self.assertNotIn("9199", encoded)
        self.assertNotIn("private_path", encoded)

    def test_rejects_network_client_with_widened_url_validation(self) -> None:
        store = InMemoryPublishedNoticeStore()
        transport = FixtureTransport()

        def network_factory(
            source_spec: IncrementalSourceSpec,
            request_budget: object,
        ) -> SourceNetworkClient:
            return WidenedNetworkClient(
                source=source_spec,
                resolver=lambda _hostname: ["93.184.216.34"],
                transport=transport,
                sleep=lambda _seconds: None,
                request_budget=request_budget,
            )

        report = refresh_published_notice_boards(
            source_specs=source_specs(),
            adapter_factory=self._adapter_factory,
            network_factory=network_factory,
            store=store,
            observed_at=FIRST_OBSERVED_AT,
            confirm_bootstrap=True,
        )

        self.assertEqual(report.state, "failed")
        self.assertEqual(
            [board.failure_codes for board in report.boards],
            [("network_invalid",), ("network_invalid",)],
        )
        self.assertEqual(transport.calls, [])

    def test_report_redacts_untrusted_operator_error_code(self) -> None:
        store = InMemoryPublishedNoticeStore()

        def hostile_factory(_board_id: str) -> KnuPublicBbsAdapter:
            raise PublishedNoticeOperatorError(
                "notice_9199_postgresql_private_path"
            )

        report = self._refresh(
            store,
            FixtureTransport(),
            adapter_factory=hostile_factory,
        )
        encoded = report.to_json()

        self.assertEqual(
            [board.failure_codes for board in report.boards],
            [("refresh_failed",), ("refresh_failed",)],
        )
        self.assertNotIn("9199", encoded)
        self.assertNotIn("private_path", encoded)


if __name__ == "__main__":
    unittest.main()
