from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "server/python"))
sys.path.insert(0, str(ROOT / "packages/noticepilot-knu-crawler"))

from knu_incremental_contracts import (  # noqa: E402
    IncrementalCollectionError,
    IncrementalSourceSpec,
    ListItem,
    ListPageResult,
    PERSONAL_CALENDAR_CONFIG,
)
from knu_notice_listing_collection import (  # noqa: E402
    ListingScanResult,
    scan_notice_listing_pages,
)
from knu_public_bbs_adapters import (  # noqa: E402
    KnuPublicBbsAdapter,
    make_board_adapter,
)
from knu_published_notice_calendar_operator import (  # noqa: E402
    refresh_published_notice_boards,
)
from knu_repeatable_ingestion import SourceNetworkClient  # noqa: E402
from noticepilot_published_notice_calendar import (  # noqa: E402
    AUTHORIZED_INSTITUTION_ID,
    COLLECTION_CHECKPOINT_SCHEMA,
    ListingCollectionCheckpoint,
    ListingCheckpointUpdate,
    validate_notice_listing,
)
from persistence.postgres_published_notice_calendar_store import (  # noqa: E402
    PublishedNoticePersistResult,
)


OBSERVED_AT = "2026-08-22T00:00:00Z"


def source_spec(board_id: str, *, maximum_pages: int = 2) -> IncrementalSourceSpec:
    collection = PERSONAL_CALENDAR_CONFIG.collection
    return IncrementalSourceSpec(
        source_id=f"published-{board_id}",
        board_id=board_id,
        mode="incremental",
        complete_list_snapshot=False,
        page_size=collection.page_size,
        maximum_pages=maximum_pages,
        maximum_notices=collection.maximum_unique_notices,
        maximum_source_http_requests=collection.maximum_physical_requests_per_board,
        frontier_window_size=collection.frontier_window_size,
    )


def item(
    board_id: str,
    notice_id: str,
    position: int,
    *,
    pinned: bool = False,
) -> ListItem:
    return ListItem(
        board_id=board_id,
        pst_sn=notice_id,
        detail_url=(
            f"https://www.kangwon.ac.kr/ko/bbs/{board_id}/detail.do"
            f"?pstSn={notice_id}"
        ),
        title=f"Synthetic notice {notice_id}",
        notice_no=notice_id,
        campus_label="춘천",
        author_label="학생지원",
        published_at="2026-08-20",
        application_period_start=None,
        application_period_end=None,
        views="1",
        pinned=pinned,
        parse_source="synthetic",
        list_position=position,
    )


def direct_page(
    board_id: str,
    values: tuple[ListItem, ...],
    *,
    page_index: int = 1,
    next_page_index: int | None,
    terminal_evidence: bool | None = None,
) -> ListPageResult:
    if terminal_evidence is not None and "terminal_evidence" not in ListPageResult.__dataclass_fields__:
        raise AssertionError("ListPageResult must expose terminal_evidence")
    kwargs = {}
    if terminal_evidence is not None:
        kwargs["terminal_evidence"] = terminal_evidence
    return ListPageResult(
        board_id=board_id,
        page_index=page_index,
        items=values,
        has_next_page=next_page_index is not None,
        next_page_index=next_page_index,
        diagnostics=(),
        **kwargs,
    )


def listing(board_id: str, notice_id: str):
    detail_url = (
        "https://biz.kangwon.ac.kr/biz/community/notice.do"
        f"?mode=view&articleNo={notice_id}&article.offset=0&articleLimit=10"
        if board_id == "biz-community-notice"
        else f"https://www.kangwon.ac.kr/ko/bbs/{board_id}/detail.do?pstSn={notice_id}"
    )
    return validate_notice_listing(
        {
            "schemaVersion": "noticepilot.noticeListing.v0.2",
            "institutionId": AUTHORIZED_INSTITUTION_ID,
            "boardId": board_id,
            "noticeId": notice_id,
            "title": f"Synthetic notice {notice_id}",
            "campusLabel": "춘천",
            "publishedDate": "2026-08-20",
            "detailUrl": detail_url,
            "observedAt": OBSERVED_AT,
        }
    )


def scan(board_id: str, *, state: str = "clean") -> ListingScanResult:
    checkpoint = (
        ListingCheckpointUpdate(
            institution_id=AUTHORIZED_INSTITUTION_ID,
            board_id=board_id,
            expected_generation=1,
            next_frontier_notice_ids=("9003", "9002", "9001"),
            bootstrap_completed=True,
            observed_at=OBSERVED_AT,
        )
        if state == "clean"
        else None
    )
    return ListingScanResult(
        source_id=f"published-{board_id}",
        board_id=board_id,
        state=state,
        stop_reason=("known_frontier_encountered" if state == "clean" else "pagination_invalid"),
        listings=(listing(board_id, "9001"),),
        checkpoint_update=checkpoint,
        page_count=1,
        physical_request_count=1,
        valid_count=1,
        invalid_count=0 if state == "clean" else 1,
        failure_codes=() if state == "clean" else ("pagination_invalid",),
    )


class ScannerBoundaryTests(unittest.TestCase):
    def test_adapter_requires_positive_terminal_evidence_for_a_full_page(self) -> None:
        board_id = "504"

        class Soup:
            def select(self, _selector: str) -> list[object]:
                return []

        def foundation_items(count: int) -> list[object]:
            return [
                SimpleNamespace(
                    pst_sn=str(9500 - index),
                    url=(
                        f"https://www.kangwon.ac.kr/ko/bbs/{board_id}/detail.do"
                        f"?pstSn={9500 - index}"
                    ),
                    title=f"Synthetic notice {9500 - index}",
                    notice_no=str(9500 - index),
                    campus="춘천",
                    author="학생지원",
                    published_at="2026-08-20",
                    application_period_start=None,
                    application_period_end=None,
                    views="1",
                    is_pinned=False,
                    parse_source="synthetic",
                )
                for index in range(count)
            ]

        def adapter(count: int) -> KnuPublicBbsAdapter:
            foundation = SimpleNamespace(
                parse_list_items=lambda *_args: (foundation_items(count), True, False),
                BeautifulSoup=lambda *_args: Soup(),
            )
            configured = make_board_adapter(board_id, foundation)
            return configured

        with self.assertRaises(IncrementalCollectionError) as raised:
            adapter(10).parse_list_page("<html></html>", page_index=1)
        self.assertEqual(getattr(raised.exception, "code", None), "pagination_invalid")

        terminal = adapter(3).parse_list_page("<html></html>", page_index=1)
        self.assertFalse(terminal.has_next_page)
        self.assertTrue(terminal.terminal_evidence)

    def test_rejects_skipped_forward_page_index(self) -> None:
        board_id = "504"
        adapter = make_board_adapter(board_id, object())
        page = direct_page(
            board_id,
            tuple(item(board_id, str(9100 - index), index) for index in range(1, 4)),
            next_page_index=3,
        )

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec(board_id, maximum_pages=1),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda _index: page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual((result.state, result.stop_reason), ("failed", "pagination_invalid"))
        self.assertEqual(result.listings, ())

    def test_terminal_bootstrap_requires_exact_three_id_frontier(self) -> None:
        board_id = "504"
        adapter = make_board_adapter(board_id, object())
        try:
            page = direct_page(
                board_id,
                (item(board_id, "9002", 1), item(board_id, "9001", 2)),
                next_page_index=None,
                terminal_evidence=True,
            )
        except AssertionError as error:
            self.fail(str(error))

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec(board_id, maximum_pages=6),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda _index: page,
            observed_at=OBSERVED_AT,
        )

        self.assertEqual((result.state, result.stop_reason), ("partial", "frontier_unavailable"))
        self.assertIsNone(result.checkpoint_update)

    def test_bootstrap_stops_cleanly_at_sixty_unique_notices_and_six_pages(self) -> None:
        board_id = "504"
        adapter = make_board_adapter(board_id, object())
        pages = {}
        for page_index in range(1, 7):
            start = 10000 - ((page_index - 1) * 10)
            pages[page_index] = direct_page(
                board_id,
                tuple(
                    item(board_id, str(start - offset), offset + 1)
                    for offset in range(10)
                ),
                page_index=page_index,
                next_page_index=page_index + 1,
            )
        calls: list[int] = []

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec(board_id, maximum_pages=6),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda page_index: (
                calls.append(page_index) or pages[page_index]
            ),
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "clean")
        self.assertEqual(result.stop_reason, "bootstrap_configured_boundary_reached")
        self.assertEqual((result.page_count, result.valid_count), (6, 60))
        self.assertEqual(result.physical_request_count, 6)
        self.assertEqual(calls, [1, 2, 3, 4, 5, 6])
        self.assertEqual(
            result.checkpoint_update.next_frontier_notice_ids,
            ("10000", "9999", "9998"),
        )

    def test_bootstrap_stops_at_sixty_non_pinned_notices(self) -> None:
        board_id = "504"
        adapter = make_board_adapter(board_id, object())
        pinned = tuple(
            item(board_id, str(1000 + offset), offset + 1, pinned=True)
            for offset in range(33)
        )
        pages = {}
        next_regular_id = 2000
        for page_index in range(1, 7):
            regular = tuple(
                item(
                    board_id,
                    str(next_regular_id + offset),
                    len(pinned) + offset + 1,
                )
                for offset in range(10)
            )
            pages[page_index] = direct_page(
                board_id,
                pinned + regular,
                page_index=page_index,
                next_page_index=page_index + 1,
            )
            next_regular_id += 10
        calls: list[int] = []

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec(board_id, maximum_pages=6),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda page_index: (
                calls.append(page_index) or pages[page_index]
            ),
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(result.state, "clean")
        self.assertEqual(result.stop_reason, "bootstrap_configured_boundary_reached")
        self.assertEqual((result.page_count, result.valid_count), (6, 93))
        self.assertEqual(result.physical_request_count, 6)
        self.assertEqual(calls, [1, 2, 3, 4, 5, 6])
        self.assertEqual(result.failure_codes, ())
        self.assertEqual(
            result.checkpoint_update.next_frontier_notice_ids,
            ("2000", "2001", "2002"),
        )

    def test_incremental_reaches_known_frontier_after_more_than_sixty_pinned_rows(
        self,
    ) -> None:
        board_id = "504"
        adapter = make_board_adapter(board_id, object())
        pinned = tuple(
            item(board_id, str(11000 + offset), offset + 1, pinned=True)
            for offset in range(61)
        )
        regular = tuple(
            item(board_id, notice_id, len(pinned) + offset + 1)
            for offset, notice_id in enumerate(
                ("10844", "10836", "10835", "10834")
            )
        )
        page = direct_page(
            board_id,
            pinned + regular,
            next_page_index=2,
        )
        prior = ListingCollectionCheckpoint(
            schema_version=COLLECTION_CHECKPOINT_SCHEMA,
            institution_id=AUTHORIZED_INSTITUTION_ID,
            board_id=board_id,
            generation=7,
            bootstrap_completed=True,
            frontier_notice_ids=("10836", "10835", "10834"),
            last_clean_at="2026-09-03T08:18:26Z",
            updated_at="2026-09-03T08:18:26Z",
        )

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec(board_id),
            prior_checkpoint=prior,
            confirm_bootstrap=False,
            fetch_page=lambda _page_index: page,
            observed_at="2026-09-04T00:30:46Z",
        )

        self.assertEqual(
            (result.state, result.stop_reason),
            ("clean", "known_frontier_encountered"),
        )
        self.assertEqual(
            result.checkpoint_update.next_frontier_notice_ids,
            ("10844", "10836", "10835"),
        )

    def test_more_than_one_hundred_twenty_eight_pinned_rows_is_partial(
        self,
    ) -> None:
        board_id = "504"
        adapter = make_board_adapter(board_id, object())
        pinned = tuple(
            item(board_id, str(11000 + offset), offset + 1, pinned=True)
            for offset in range(129)
        )

        result = scan_notice_listing_pages(
            adapter=adapter,
            source_spec=source_spec(board_id),
            prior_checkpoint=None,
            confirm_bootstrap=True,
            fetch_page=lambda _page_index: direct_page(
                board_id,
                pinned,
                next_page_index=2,
            ),
            observed_at=OBSERVED_AT,
        )

        self.assertEqual(
            (result.state, result.stop_reason),
            ("partial", "maximum_pinned_notices_reached"),
        )
        self.assertEqual(result.valid_count, 128)
        self.assertIsNone(result.checkpoint_update)


class AtomicStore:
    def __init__(self) -> None:
        self.legacy_calls = 0
        self.batch_calls: list[tuple[object, ...]] = []

    def load_checkpoint(self, _institution_id: str, _board_id: str) -> object:
        return object()

    def apply_observations(self, **_kwargs: object) -> PublishedNoticePersistResult:
        self.legacy_calls += 1
        return PublishedNoticePersistResult(1, 0, 0, 0, 0, 0, True)

    def apply_observation_batch(self, *, observations: tuple[object, ...]):
        self.batch_calls.append(observations)
        return tuple(
            PublishedNoticePersistResult(1, 0, 0, 0, 0, 0, True)
            for _item in observations
        )

    def list_entries(self, *_args: object) -> tuple[()]:
        return ()


def network_factory(source: IncrementalSourceSpec, request_budget: object):
    return SourceNetworkClient(
        source=source,
        resolver=lambda _hostname: ["93.184.216.34"],
        transport=lambda *_args: (_ for _ in ()).throw(AssertionError("network not expected")),
        sleep=lambda _seconds: None,
        request_budget=request_budget,
    )


class WholeRunStagingTests(unittest.TestCase):
    def run_operator(self, scans: dict[str, ListingScanResult], store: AtomicStore):
        board_ids = PERSONAL_CALENDAR_CONFIG.canonical_board_ids
        with mock.patch(
            "knu_published_notice_calendar_operator._scan_board",
            side_effect=lambda **kwargs: scans[kwargs["source"].board_id],
        ):
            return refresh_published_notice_boards(
                source_specs=tuple(source_spec(board_id) for board_id in board_ids),
                adapter_factory=lambda board_id: make_board_adapter(board_id, object()),
                network_factory=network_factory,
                store=store,
                observed_at=OBSERVED_AT,
                confirm_bootstrap=False,
            )

    def test_one_partial_source_blocks_every_durable_write(self) -> None:
        board_ids = PERSONAL_CALENDAR_CONFIG.canonical_board_ids
        scans = {board_id: scan(board_id) for board_id in board_ids}
        scans["719"] = scan("719", state="partial")
        store = AtomicStore()

        report = self.run_operator(scans, store)

        self.assertEqual(report.state, "partial")
        self.assertEqual(report.inserted_count, 0)
        self.assertEqual(store.legacy_calls, 0)
        self.assertEqual(store.batch_calls, [])
        self.assertTrue(all(not board.checkpoint_advanced for board in report.boards))

    def test_seven_clean_sources_use_one_ordered_batch(self) -> None:
        board_ids = PERSONAL_CALENDAR_CONFIG.canonical_board_ids
        scans = {board_id: scan(board_id) for board_id in board_ids}
        store = AtomicStore()

        report = self.run_operator(scans, store)

        self.assertEqual(report.state, "clean")
        self.assertEqual(report.inserted_count, 7)
        self.assertEqual(store.legacy_calls, 0)
        self.assertEqual(len(store.batch_calls), 1)
        self.assertEqual(
            tuple(item.board_id for item in store.batch_calls[0]),
            board_ids,
        )
        self.assertTrue(all(board.checkpoint_advanced for board in report.boards))


if __name__ == "__main__":
    unittest.main()
