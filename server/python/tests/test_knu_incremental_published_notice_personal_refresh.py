from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[3]
SERVER_ROOT = ROOT / "server/python"
PACKAGE_ROOT = ROOT / "packages/noticepilot-knu-crawler"
sys.path.insert(0, str(SERVER_ROOT))
sys.path.insert(0, str(PACKAGE_ROOT))

from knu_published_notice_calendar_operator import (  # noqa: E402
    PublishedNoticeBoardRefreshResult,
    PublishedNoticeRefreshReport,
)
from noticepilot_published_notice_calendar import (  # noqa: E402
    COLLECTION_CHECKPOINT_SCHEMA,
    ListingCollectionCheckpoint,
)


DATABASE_URL = (
    "postgresql://noticepilot_local:private_test_password@"
    "127.0.0.1:55433/noticepilot_local"
)
BOARD_IDS = ("504", "715", "717", "719", "720", "721", "biz-community-notice")


def checkpoint(board_id: str) -> ListingCollectionCheckpoint:
    return ListingCollectionCheckpoint(
        schema_version=COLLECTION_CHECKPOINT_SCHEMA,
        institution_id="kangwon.ac.kr",
        board_id=board_id,
        generation=1,
        bootstrap_completed=True,
        frontier_notice_ids=("9999", "9998", "9997"),
        last_clean_at="2026-08-17T00:00:00Z",
        updated_at="2026-08-17T00:00:00Z",
    )


def clean_report(
    board_ids: tuple[str, ...] = BOARD_IDS,
) -> PublishedNoticeRefreshReport:
    boards = tuple(
        PublishedNoticeBoardRefreshResult(
            board_id=board_id,
            state="clean",
            page_count=1,
            physical_request_count=2,
            valid_count=3,
            invalid_count=0,
            inserted_count=0,
            updated_count=0,
            unchanged_count=3,
            stale_count=0,
            conflict_count=0,
            preserved_count=20,
            checkpoint_advanced=True,
            failure_codes=(),
        )
        for board_id in board_ids
    )
    return PublishedNoticeRefreshReport(
        state="clean",
        boards=boards,
        page_count=len(board_ids),
        physical_request_count=len(board_ids) * 2,
        valid_count=len(board_ids) * 3,
        invalid_count=0,
        inserted_count=0,
        updated_count=0,
        unchanged_count=len(board_ids) * 3,
        stale_count=0,
        conflict_count=0,
        preserved_count=len(board_ids) * 20,
    )


class FakeStore:
    def __init__(self, checkpoints: dict[str, object]) -> None:
        self.checkpoints = checkpoints

    def load_checkpoint(self, institution_id: str, board_id: str) -> object:
        if institution_id != "kangwon.ac.kr":
            raise AssertionError("unexpected institution")
        return self.checkpoints.get(board_id)

    def apply_observations(self, **_kwargs: object) -> object:
        raise AssertionError("refresh stub owns persistence")

    def list_entries(self, *_args: object) -> tuple[()]:
        return ()


class Cursor:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row

    def __enter__(self) -> "Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, _sql: str) -> None:
        return None

    def fetchone(self) -> tuple[object, ...]:
        return self.row


class Connection:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def cursor(self) -> Cursor:
        return Cursor(self.row)


class PersonalRefreshTests(unittest.TestCase):
    def subject(self):
        import knu_published_notice_calendar_personal_refresh as subject

        return subject

    def test_configured_refresh_contract_and_checkpoint_requirement(self) -> None:
        subject = self.subject()
        calls: list[dict[str, object]] = []

        def refresh(**kwargs: object) -> PublishedNoticeRefreshReport:
            calls.append(kwargs)
            return clean_report(tuple(spec.board_id for spec in kwargs["source_specs"]))

        checkpoints = {
            board_id: checkpoint(board_id)
            for board_id in BOARD_IDS
        }
        report = subject.run_personal_refresh(
            database_url=DATABASE_URL,
            database_guard=lambda _url: None,
            store_factory=lambda _url: FakeStore(checkpoints),
            foundation_loader=lambda _root: object(),
            adapter_factory=lambda _board_id, _foundation: object(),
            network_factory=lambda *_args: object(),
            refresh=refresh,
            observed_at=lambda: "2026-08-17T00:00:00Z",
        )
        self.assertEqual(report.state, "clean")

        self.assertEqual(len(calls), 1)
        specs = calls[0]["source_specs"]
        self.assertEqual(tuple(spec.board_id for spec in specs), BOARD_IDS)
        self.assertTrue(all(spec.page_size == 10 for spec in specs))
        self.assertEqual(
            {spec.board_id: spec.maximum_pages for spec in specs},
            {
                "504": 2,
                "715": 2,
                "717": 2,
                "719": 2,
                "720": 2,
                "721": 2,
                "biz-community-notice": 3,
            },
        )
        self.assertTrue(all(spec.maximum_notices == 60 for spec in specs))
        self.assertTrue(all(spec.maximum_source_http_requests == 8 for spec in specs))
        self.assertTrue(all(spec.frontier_window_size == 3 for spec in specs))
        self.assertEqual(
            sum(spec.maximum_source_http_requests for spec in specs),
            56,
        )
        self.assertFalse(calls[0]["confirm_bootstrap"])

    def test_deadline_interrupts_a_hung_runner_and_restores_signal_state(self) -> None:
        subject = self.subject()
        handlers: list[object] = []
        timers: list[tuple[object, float]] = []
        previous = object()

        def install(_signal_number: object, handler: object) -> object:
            handlers.append(handler)
            return previous

        def set_timer(timer: object, seconds: float) -> None:
            timers.append((timer, seconds))

        with (
            mock.patch.object(subject.signal, "signal", side_effect=install),
            mock.patch.object(subject.signal, "setitimer", side_effect=set_timer),
            self.assertRaises(subject._PersonalRefreshDeadline),
        ):
            subject._run_with_deadline(
                lambda **_kwargs: handlers[-1](None, None)
            )

        self.assertEqual(
            timers,
            [
                (subject.signal.ITIMER_REAL, 240),
                (subject.signal.ITIMER_REAL, 0),
            ],
        )
        self.assertEqual(handlers[-1], previous)

    def test_missing_checkpoint_fails_before_network_refresh(self) -> None:
        subject = self.subject()
        refresh_calls: list[int] = []
        cases = (
            {},
            {
                board_id: checkpoint(board_id)
                for board_id in BOARD_IDS[:-1]
            },
        )
        for checkpoints in cases:
            with self.assertRaises(subject.PersonalRefreshError):
                subject.run_personal_refresh(
                    database_url=DATABASE_URL,
                    database_guard=lambda _url: None,
                    store_factory=lambda _url, values=checkpoints: FakeStore(values),
                    foundation_loader=lambda _root: object(),
                    adapter_factory=lambda _board_id, _foundation: object(),
                    network_factory=lambda *_args: object(),
                    refresh=lambda **_kwargs: refresh_calls.append(1),
                    observed_at=lambda: "2026-08-17T00:00:00Z",
                )
        self.assertEqual(refresh_calls, [])

    def test_personal_database_guard_is_exact_and_redacted(self) -> None:
        subject = self.subject()
        subject.require_personal_postgres17(
            DATABASE_URL,
            connector=lambda _url: Connection(
                ("noticepilot_local", "170011", "127.0.0.1")
            ),
        )
        for invalid in (
            "postgresql://noticepilot_local:password@127.0.0.1:55432/noticepilot_local",
            "postgresql://noticepilot_local:password@127.0.0.1:55433/noticepilot_test",
            "postgresql://noticepilot_local:password@example.com:55433/noticepilot_local",
            "postgresql://noticepilot_local@127.0.0.1:55433/noticepilot_local",
        ):
            with self.assertRaises(subject.PersonalRefreshError) as raised:
                subject.require_personal_postgres17(invalid)
            self.assertEqual(str(raised.exception), "database_invalid")

    def test_cli_is_exact_and_never_serializes_sensitive_failures(self) -> None:
        subject = self.subject()
        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = subject.main(
                ["refresh"],
                environ={subject.DATABASE_URL_ENV: DATABASE_URL},
                runner=lambda **_kwargs: clean_report(),
            )
        self.assertEqual(status, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(stdout.getvalue().strip(), clean_report().to_json())

        retired_calls: list[dict[str, object]] = []
        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = subject.main(
                ["bootstrap", "--confirm-bootstrap"],
                environ={subject.DATABASE_URL_ENV: DATABASE_URL},
                runner=lambda **kwargs: (
                    retired_calls.append(kwargs) or clean_report()
                ),
            )
        self.assertEqual(status, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), subject.GENERIC_FAILURE + "\n")
        self.assertEqual(retired_calls, [])

        for arguments in (
            ["bootstrap"],
            ["refresh", "--confirm-bootstrap"],
            ["business-bootstrap", "--confirm-business-bootstrap"],
            ["720"],
        ):
            stdout = StringIO()
            stderr = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = subject.main(
                    arguments,
                    environ={subject.DATABASE_URL_ENV: DATABASE_URL},
                    runner=lambda **_kwargs: (_ for _ in ()).throw(
                        RuntimeError(
                            "title 9999 postgresql://user:password@private/path"
                        )
                    ),
                )
            self.assertEqual(status, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), subject.GENERIC_FAILURE + "\n")


if __name__ == "__main__":
    unittest.main()
