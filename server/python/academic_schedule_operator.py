#!/usr/bin/env python3
"""Private, bounded operator for the 2026 KNU academic schedule sources."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Callable
from urllib.parse import parse_qs, urlparse


def _load_repeatable_ingestion() -> ModuleType:
    path = Path(__file__).with_name("knu_repeatable_ingestion.py")
    specification = importlib.util.spec_from_file_location(
        "academic_operator_repeatable_ingestion", path
    )
    if specification is None or specification.loader is None:
        raise RuntimeError("shared ingestion module unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


repeatable = _load_repeatable_ingestion()
base = repeatable.base
IngestionError = repeatable.IngestionError
HttpResponse = repeatable.HttpResponse
SourceSpec = repeatable.SourceSpec
SourceNetworkClient = repeatable.SourceNetworkClient
SourceRobotsPolicy = repeatable.SourceRobotsPolicy
_RunLock = repeatable._RunLock
_prepare_state_root_for_lock = repeatable._prepare_state_root_for_lock

_PACKAGE_ROOT = (
    Path(__file__).resolve().parents[2] / "packages" / "noticepilot-knu-crawler"
)
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from noticepilot_academic_schedule_operator_runtime import (  # noqa: E402
    AcademicBoardProcessResult,
    AcademicFeedRenderSnapshot,
    AcademicScheduleBoardProcessor,
    count_active_academic_feeds,
    render_academic_feed_snapshot,
)


REPORT_SCHEMA = "noticepilot.academicPrivateOperatorReport.v0.1"
SUPPORTED_YEAR = 2026
SOURCES = (
    SourceSpec("academic-714", "714", 1, False, {}),
    SourceSpec("academic-873", "873", 1, False, {}),
)


@dataclass(frozen=True)
class AcademicScheduleOperatorResult:
    exit_code: int
    status: str
    board_results: tuple[AcademicBoardProcessResult, ...]
    feed_verification_status: str
    report_path: str

    def stdout_json(self) -> str:
        completed = sum(item.status != "failed" for item in self.board_results)
        return json.dumps(
            {
                "status": self.status,
                "completedBoardCount": completed,
                "failedBoardCount": len(self.board_results) - completed,
                "feedVerificationStatus": self.feed_verification_status,
                "reportId": Path(self.report_path).stem,
            },
            separators=(",", ":"),
        )


class AcademicAnnualNetworkClient(SourceNetworkClient):
    """S1-B network client restricted to one exact annual list URL."""

    _enforces_paged_list_query = False

    def __init__(self, *, year: int, **arguments: object) -> None:
        super().__init__(**arguments)
        self._year = year

    def _validate(
        self,
        url: str,
        kind: str,
        expected_list_page: int | None = None,
    ) -> tuple[str, str, str]:
        if kind == "robots":
            return super()._validate(url, kind, expected_list_page)
        if kind != "list":
            raise IngestionError("url_policy_rejected")
        try:
            parsed = urlparse(url)
            query = parse_qs(parsed.query, strict_parsing=True)
            port = parsed.port
        except ValueError as error:
            raise IngestionError("url_policy_rejected") from error
        if (
            parsed.scheme != "https"
            or parsed.hostname != "www.kangwon.ac.kr"
            or parsed.path != f"/ko/bbs/{self.source.board_id}/list.do"
            or parsed.query != f"searchYear={self._year}"
            or query != {"searchYear": [str(self._year)]}
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.fragment != ""
        ):
            raise IngestionError("url_policy_rejected")
        return super()._validate(url, kind, expected_list_page)


def _list_url(board_id: str, year: int) -> str:
    return (
        f"https://www.kangwon.ac.kr/ko/bbs/{board_id}/list.do"
        f"?searchYear={year}"
    )


def _prepare_reports_root(root: Path) -> Path:
    reports = root / "reports"
    if reports.exists():
        if not base._is_private_mode(reports, "directory"):
            raise IngestionError("reports_not_private")
    else:
        reports.mkdir(mode=0o700)
        reports.chmod(0o700)
    return reports


def _failed_board_result(board_id: str) -> AcademicBoardProcessResult:
    return AcademicBoardProcessResult(
        board_id=board_id,
        status="failed",
        capture_status="failed",
        fetched=0,
        normalized=0,
        unchanged=0,
        bound=0,
        activated=0,
        review_only=0,
        skipped=0,
        activation_statuses=(),
    )


def _board_report(result: AcademicBoardProcessResult) -> dict[str, object]:
    failed = result.status == "failed"
    return {
        "boardId": result.board_id,
        "status": "failed" if failed else "completed",
        "fetched": result.fetched,
        "normalized": result.normalized,
        "unchanged": result.unchanged,
        "bound": result.bound,
        "activated": result.activated,
        "reviewOnly": result.review_only,
        "skipped": result.skipped,
        "failed": 1 if failed else 0,
    }


def _before_feed_verification(
    database_url: str, verification_token: str | None
) -> tuple[dict[str, object], AcademicFeedRenderSnapshot | None]:
    try:
        active_count = count_active_academic_feeds(database_url=database_url)
    except Exception:
        return {"status": "failed"}, None
    if active_count == 0:
        return {
            "status": "skipped_no_active_feed",
            "activeFeedCount": active_count,
        }, None
    if not verification_token:
        return {
            "status": "skipped_no_verification_token",
            "activeFeedCount": active_count,
        }, None
    try:
        snapshot = render_academic_feed_snapshot(
            database_url=database_url, token=verification_token
        )
    except Exception:
        snapshot = None
    if snapshot is None:
        return {"status": "failed", "activeFeedCount": active_count}, None
    return {"status": "pending", "activeFeedCount": active_count}, snapshot


def _finish_feed_verification(
    *,
    database_url: str,
    verification_token: str | None,
    details: dict[str, object],
    before: AcademicFeedRenderSnapshot | None,
) -> dict[str, object]:
    if details["status"] != "pending" or before is None or not verification_token:
        return details
    try:
        after = render_academic_feed_snapshot(
            database_url=database_url, token=verification_token
        )
    except Exception:
        after = None
    if (
        after is None
        or after.feed_id != before.feed_id
        or after.profile_id != before.profile_id
        or after.token_fingerprint != before.token_fingerprint
    ):
        return {
            "status": "failed",
            "activeFeedCount": details["activeFeedCount"],
        }
    return {
        "status": "verified",
        "activeFeedCount": details["activeFeedCount"],
        "feedId": before.feed_id,
        "profileId": before.profile_id,
        "tokenFingerprint": before.token_fingerprint,
        "beforeEventCount": before.event_count,
        "afterEventCount": after.event_count,
        "beforeIcsSha256": before.ics_sha256,
        "afterIcsSha256": after.ics_sha256,
    }


def run_operator(
    *,
    year: int,
    state_root: str,
    confirm_live: bool,
    database_url: str | None = None,
    verification_token: str | None = None,
    resolver: Callable[[str], list[str]] = base._system_resolver,
    transport: Callable[[str, str, str, str], HttpResponse] = base._real_transport,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], str] = base._now_utc_iso,
) -> AcademicScheduleOperatorResult:
    if (
        isinstance(year, bool)
        or year != SUPPORTED_YEAR
        or not confirm_live
    ):
        raise IngestionError("argument_invalid")
    selected_database_url = database_url or os.environ.get(
        "NOTICEPILOT_ACADEMIC_DATABASE_URL"
    )
    if (
        not isinstance(selected_database_url, str)
        or not selected_database_url.strip()
    ):
        raise IngestionError("argument_invalid")
    token = (
        verification_token
        if verification_token is not None
        else os.environ.get("NOTICEPILOT_ACADEMIC_FEED_TOKEN")
    )
    root = _prepare_state_root_for_lock(state_root)
    started_at = now()
    run_id = f"acadoprun_{uuid.uuid4().hex}"

    with _RunLock(root):
        reports_root = _prepare_reports_root(root)
        processor = AcademicScheduleBoardProcessor.from_database_url(
            selected_database_url
        )
        feed_details, before_feed = _before_feed_verification(
            selected_database_url, token
        )
        board_results: list[AcademicBoardProcessResult] = []
        for source in SOURCES:
            requested_url = _list_url(source.board_id, year)
            try:
                network = AcademicAnnualNetworkClient(
                    source=source,
                    year=year,
                    resolver=resolver,
                    transport=transport,
                    sleep=sleep,
                )
                robots = SourceRobotsPolicy(network)
                robots.ensure_allowed(requested_url, "list")
                body, content_type = network.fetch(
                    requested_url, "list", robots.ensure_allowed
                )
                result = processor.process_board(
                    board_id=source.board_id,
                    year=year,
                    requested_url=requested_url,
                    body_bytes=body,
                    content_type=content_type,
                    fetched_at=now(),
                )
                if (
                    not isinstance(result, AcademicBoardProcessResult)
                    or result.board_id != source.board_id
                    or result.status == "failed"
                ):
                    raise IngestionError("board_processing_failed")
                board_results.append(result)
            except Exception:
                board_results.append(_failed_board_result(source.board_id))

        feed_details = _finish_feed_verification(
            database_url=selected_database_url,
            verification_token=token,
            details=feed_details,
            before=before_feed,
        )
        completed = sum(item.status != "failed" for item in board_results)
        if completed == len(SOURCES):
            status, exit_code = "completed", 0
        elif completed:
            status, exit_code = "partial", 2
        else:
            status, exit_code = "failed", 1
        report = {
            "schemaVersion": REPORT_SCHEMA,
            "runId": run_id,
            "status": status,
            "year": year,
            "startedAt": started_at,
            "finishedAt": now(),
            "boards": [_board_report(result) for result in board_results],
            "feedVerification": feed_details,
            "productionAuthorization": False,
            "schedulerEnabled": False,
        }
        report_path = reports_root / f"{run_id}.json"
        base._atomic_write(
            report_path,
            json.dumps(
                report,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n",
        )
        return AcademicScheduleOperatorResult(
            exit_code=exit_code,
            status=status,
            board_results=tuple(board_results),
            feed_verification_status=str(feed_details["status"]),
            report_path=str(report_path),
        )


class _RedactedArgumentParser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        raise IngestionError("argument_invalid")


def _argument_parser() -> argparse.ArgumentParser:
    parser = _RedactedArgumentParser(add_help=False)
    commands = parser.add_subparsers(
        dest="command", parser_class=_RedactedArgumentParser
    )
    run = commands.add_parser("run", add_help=False)
    run.add_argument("--year", required=True, type=int)
    run.add_argument("--state-root", required=True)
    run.add_argument("--confirm-live", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        arguments = _argument_parser().parse_args(argv)
        if arguments.command != "run":
            raise IngestionError("argument_invalid")
        result = run_operator(
            year=arguments.year,
            state_root=arguments.state_root,
            confirm_live=arguments.confirm_live,
        )
        if result.exit_code in {0, 2}:
            print(result.stdout_json())
        else:
            print("Academic schedule operator failed.", file=sys.stderr)
        return result.exit_code
    except KeyboardInterrupt:
        print("Academic schedule operator failed.", file=sys.stderr)
        return 130
    except Exception:
        print("Academic schedule operator failed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
