#!/usr/bin/env python3
"""Route S S1-B private, repeatable multi-source normalized-notice ingestion.

This is deliberately an ingestion-only boundary.  It never calls candidate,
reconciliation, event, snapshot, or feed code.
"""

from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import re
import shutil
import stat
import sys
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

INSTITUTION_ID = "kangwon.ac.kr"
REGISTRY_SCHEMA = "noticepilot.routeS.sourceRegistry.v1"
CHECKPOINT_SCHEMA = "noticepilot.routeS.repeatableCheckpoint.v1"
MANIFEST_SCHEMA = "noticepilot.routeS.repeatableBatchManifest.v1"
HANDOFF_SCHEMA = "noticepilot.routeS.observationHandoff.v1"
MAX_DETAILS = 5
SOURCE_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
BATCH_ID_RE = re.compile(r"batch-[0-9a-f]{64}")
CONTENT_HASH_RE = re.compile(r"[0-9a-f]{64}")
SYSTEM_SYMLINK_ALIASES = frozenset({Path("/var")})
UNBOUND_BATCH_ID = "batch-" + ("0" * 64)


def _load_s1a() -> ModuleType:
    """Load shared transport and private-write primitives without widening S1-A."""

    path = Path(__file__).with_name("knu_live_ingestion.py")
    specification = importlib.util.spec_from_file_location("route_s1a_shared", path)
    if specification is None or specification.loader is None:
        raise RuntimeError("shared module unavailable")
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


base = _load_s1a()

sys.path.insert(0, str(Path(__file__).resolve().parent))
from knu_incremental_contracts import (  # noqa: E402
    CHECKPOINT_V2_SCHEMA,
    HANDOFF_V2_SCHEMA,
    MANIFEST_V2_SCHEMA,
    REGISTRY_V2_SCHEMA,
    DetailOutcome,
    IncrementalCheckpoint,
    IncrementalCollectionError,
    IncrementalSourceSpec,
    IncrementalSourceState,
    SourceScanResult,
    load_incremental_checkpoint,
    load_incremental_registry,
    observation_hash,
)
from knu_incremental_scanner import (  # noqa: E402
    RequestBudget,
    finalize_source_scan,
    scan_list_pages,
)
from knu_public_bbs_adapters import make_board_adapter  # noqa: E402
from knu_source_transport import (  # noqa: E402
    MAX_ATTEMPTS,
    MAX_HTTP_REQUESTS,
    MAX_REDIRECTS,
    HttpResponse,
    IngestionError,
    SourceNetworkClient,
    SourceRobotsPolicy,
    _list_query_page,
    _validate_source_url,
)


@dataclass(frozen=True)
class SourceSpec:
    source_id: str
    board_id: str
    max_details: int
    complete_list_snapshot: bool
    board: dict[str, Any]


@dataclass(frozen=True)
class SourceOutcome:
    source: SourceSpec
    result: str
    selected_pst_sns: tuple[str, ...]
    listed_pst_sns: tuple[str, ...]
    normalized: tuple[dict[str, Any], ...]
    failure_codes: tuple[str, ...]


@dataclass(frozen=True)
class IncrementalSourceOutcome:
    source: IncrementalSourceSpec
    result: str
    normalized: tuple[dict[str, Any], ...]
    scan_result: SourceScanResult
    next_state: IncrementalSourceState | None


@dataclass(frozen=True)
class IngestionResult:
    exit_code: int
    result: str
    source_count: int
    clean_source_count: int
    partial_source_count: int
    failed_source_count: int
    notice_count: int
    changed_count: int

    def stdout_json(self) -> str:
        return json.dumps(
            {
                "status": "ingested",
                "result": self.result,
                "sourceCount": self.source_count,
                "cleanSourceCount": self.clean_source_count,
                "partialSourceCount": self.partial_source_count,
                "failedSourceCount": self.failed_source_count,
                "noticeCount": self.notice_count,
                "changedCount": self.changed_count,
            },
            separators=(",", ":"),
        )


def _result(outcomes: list[SourceOutcome], changed_count: int = 0) -> IngestionResult:
    clean = sum(item.result == "clean" for item in outcomes)
    partial = sum(item.result == "partial" for item in outcomes)
    failed = sum(item.result == "failed" for item in outcomes)
    notice_count = sum(len(item.normalized) for item in outcomes)
    if not outcomes or (failed == len(outcomes) and notice_count == 0):
        status, exit_code = "failed", 1
    elif partial or failed:
        status, exit_code = "partial", 2
    else:
        status, exit_code = "clean", 0
    return IngestionResult(exit_code, status, len(outcomes), clean, partial, failed, notice_count, changed_count)


def _contains_symlink_component(path: Path) -> bool:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            item = current.lstat()
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(item.st_mode) and current not in SYSTEM_SYMLINK_ALIASES:
            return True
    return False


def _private_registry_path(path_value: str) -> Path:
    path = Path(path_value)
    if (
        not path.is_absolute()
        or _contains_symlink_component(path)
        or not base._is_private_mode(path, "file")
    ):
        raise IngestionError("source_registry_invalid")
    if path.parent.is_symlink() or not base._is_private_mode(path.parent, "directory"):
        raise IngestionError("source_registry_invalid")
    return path.resolve()


def _prepare_state_root_for_lock(path_value: str) -> Path:
    """Create only the private root before acquiring its run lock."""

    root = base._validate_state_root_path(path_value)
    if _contains_symlink_component(root):
        raise IngestionError("state_root_invalid")
    if not root.exists():
        try:
            root.mkdir(mode=0o700)
        except FileExistsError:
            pass
    if not base._is_private_mode(root, "directory"):
        raise IngestionError("state_root_not_private")
    return root


def _prepare_batches_root(root: Path) -> Path:
    batches = root / "batches"
    if batches.exists():
        if not base._is_private_mode(batches, "directory"):
            raise IngestionError("batches_not_private")
    else:
        batches.mkdir(mode=0o700)
        batches.chmod(0o700)
    return batches


def _canonical_boards(foundation_root: Path) -> dict[str, dict[str, Any]]:
    try:
        values = json.loads((foundation_root / "configs" / "knu_board_registry.v0.2.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise IngestionError("foundation_registry_invalid") from error
    if not isinstance(values, list):
        raise IngestionError("foundation_registry_invalid")
    boards = {
        str(value.get("boardId")): value
        for value in values
        if isinstance(value, dict) and value.get("canonical") is True and str(value.get("boardId", "")).isdigit()
    }
    if not boards:
        raise IngestionError("foundation_registry_invalid")
    return boards


def _load_source_registry(path: Path, foundation_root: Path, selected_ids: tuple[str, ...]) -> list[SourceSpec]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise IngestionError("source_registry_invalid") from error
    if (
        not isinstance(value, dict)
        or value.get("schemaVersion") != REGISTRY_SCHEMA
        or value.get("institutionId") != INSTITUTION_ID
        or not isinstance(value.get("sources"), list)
        or not value["sources"]
    ):
        raise IngestionError("source_registry_invalid")
    canonical = _canonical_boards(foundation_root)
    sources: list[SourceSpec] = []
    seen_ids: set[str] = set()
    seen_boards: set[str] = set()
    for raw in value["sources"]:
        if not isinstance(raw, dict):
            raise IngestionError("source_registry_invalid")
        source_id = raw.get("sourceId")
        board_id = raw.get("boardId")
        max_details = raw.get("maxDetails")
        complete = raw.get("completeListSnapshot", False)
        if (
            not isinstance(source_id, str)
            or SOURCE_ID_RE.fullmatch(source_id) is None
            or not isinstance(board_id, str)
            or board_id not in canonical
            or not isinstance(max_details, int)
            or isinstance(max_details, bool)
            or not 1 <= max_details <= MAX_DETAILS
            or not isinstance(complete, bool)
            or source_id in seen_ids
            or board_id in seen_boards
            or set(raw) - {"sourceId", "boardId", "maxDetails", "completeListSnapshot"}
        ):
            raise IngestionError("source_registry_invalid")
        seen_ids.add(source_id)
        seen_boards.add(board_id)
        sources.append(SourceSpec(source_id, board_id, max_details, complete, canonical[board_id]))
    if selected_ids:
        if len(set(selected_ids)) != len(selected_ids) or any(SOURCE_ID_RE.fullmatch(value) is None for value in selected_ids):
            raise IngestionError("argument_invalid")
        requested = set(selected_ids)
        sources = [item for item in sources if item.source_id in requested]
        if len(sources) != len(requested):
            raise IngestionError("source_registry_invalid")
    return sources


def _registry_schema(path: Path) -> str:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise IngestionError("source_registry_invalid") from error
    if not isinstance(value, dict) or not isinstance(value.get("schemaVersion"), str):
        raise IngestionError("source_registry_invalid")
    return value["schemaVersion"]


def _selected_incremental_sources(
    sources: tuple[IncrementalSourceSpec, ...],
    selected_ids: tuple[str, ...],
) -> tuple[IncrementalSourceSpec, ...]:
    if not selected_ids:
        return sources
    if (
        len(set(selected_ids)) != len(selected_ids)
        or any(SOURCE_ID_RE.fullmatch(value) is None for value in selected_ids)
    ):
        raise IngestionError("argument_invalid")
    requested = set(selected_ids)
    selected = tuple(source for source in sources if source.source_id in requested)
    if len(selected) != len(requested):
        raise IngestionError("source_registry_invalid")
    return selected


def _read_state_schema(path: Path) -> str:
    if not base._is_private_mode(path, "file"):
        raise IngestionError("checkpoint_not_private")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise IngestionError("checkpoint_invalid") from error
    if not isinstance(value, dict) or not isinstance(value.get("schemaVersion"), str):
        raise IngestionError("checkpoint_invalid")
    return value["schemaVersion"]


def _state_root_schemas(root_value: str) -> tuple[tuple[str, str], ...]:
    root = base._validate_state_root_path(root_value)
    if not root.exists():
        return ()
    if not base._is_private_mode(root, "directory"):
        raise IngestionError("checkpoint_not_private")
    markers: list[tuple[str, str]] = []
    for name in ("checkpoint.json", "handoff.json"):
        path = root / name
        if path.exists() or path.is_symlink():
            markers.append((name, _read_state_schema(path)))
    batches = root / "batches"
    if batches.exists() or batches.is_symlink():
        if not base._is_private_mode(batches, "directory"):
            raise IngestionError("checkpoint_not_private")
        for batch in batches.iterdir():
            if not (
                batch.name.startswith(".stage-")
                or BATCH_ID_RE.fullmatch(batch.name) is not None
            ):
                continue
            if not base._is_private_mode(batch, "directory"):
                raise IngestionError("checkpoint_not_private")
            manifest = batch / "manifest.json"
            if manifest.exists() or manifest.is_symlink():
                markers.append(
                    (
                        manifest.relative_to(root).as_posix(),
                        _read_state_schema(manifest),
                    )
                )
    return tuple(markers)


def _assert_state_root_version(root_value: str, registry_schema: str) -> None:
    if registry_schema == REGISTRY_SCHEMA:
        expected = {
            "checkpoint.json": CHECKPOINT_SCHEMA,
            "handoff.json": HANDOFF_SCHEMA,
            "manifest.json": MANIFEST_SCHEMA,
        }
    elif registry_schema == REGISTRY_V2_SCHEMA:
        expected = {
            "checkpoint.json": CHECKPOINT_V2_SCHEMA,
            "handoff.json": HANDOFF_V2_SCHEMA,
            "manifest.json": MANIFEST_V2_SCHEMA,
        }
    else:
        raise IngestionError("source_registry_invalid")
    for marker, actual_schema in _state_root_schemas(root_value):
        expected_schema = expected[Path(marker).name]
        if actual_schema != expected_schema:
            raise IngestionError("checkpoint_invalid")


def _load_incremental_checkpoint(
    root: Path,
    registry: Any,
) -> IncrementalCheckpoint:
    checkpoint_path = root / "checkpoint.json"
    if not checkpoint_path.exists():
        return IncrementalCheckpoint(INSTITUTION_ID, {})
    try:
        return load_incremental_checkpoint(checkpoint_path, registry)
    except IncrementalCollectionError as error:
        raise IngestionError("checkpoint_invalid") from error


class _RunLock:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._descriptor: int | None = None

    def acquire(self) -> None:
        path = self._root / "run.lock"
        if path.exists() or path.is_symlink():
            if not base._is_private_mode(path, "file"):
                raise IngestionError("run_lock_invalid")
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            self._descriptor = os.open(path, flags, 0o600)
            item = os.fstat(self._descriptor)
            if not stat.S_ISREG(item.st_mode) or item.st_mode & 0o077:
                raise IngestionError("run_lock_invalid")
            os.fchmod(self._descriptor, 0o600)
            fcntl.flock(self._descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except IngestionError:
            self.close()
            raise
        except BlockingIOError as error:
            self.close()
            raise IngestionError("run_locked") from error
        except OSError as error:
            self.close()
            raise IngestionError("run_lock_invalid") from error

    def close(self) -> None:
        if self._descriptor is not None:
            try:
                fcntl.flock(self._descriptor, fcntl.LOCK_UN)
            finally:
                os.close(self._descriptor)
                self._descriptor = None

    def __enter__(self) -> _RunLock:
        self.acquire()
        return self

    def __exit__(self, _type: object, _value: object, _traceback: object) -> None:
        self.close()


def _load_checkpoint(root: Path, source_specs: list[SourceSpec]) -> dict[str, Any]:
    path = root / "checkpoint.json"
    if not path.exists():
        return {"schemaVersion": CHECKPOINT_SCHEMA, "institutionId": INSTITUTION_ID, "sourceStates": {}}
    if not base._is_private_mode(path, "file"):
        raise IngestionError("checkpoint_not_private")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise IngestionError("checkpoint_invalid") from error
    if (
        not isinstance(value, dict)
        or value.get("schemaVersion") != CHECKPOINT_SCHEMA
        or value.get("institutionId") != INSTITUTION_ID
        or not isinstance(value.get("sourceStates"), dict)
    ):
        raise IngestionError("checkpoint_invalid")
    known = {source.source_id: source for source in source_specs}
    for source_id, state in value["sourceStates"].items():
        if not isinstance(source_id, str) or source_id not in known or not isinstance(state, dict):
            raise IngestionError("checkpoint_invalid")
        if state.get("boardId") != known[source_id].board_id:
            raise IngestionError("checkpoint_invalid")
        hashes = state.get("sourceNoticeContentHashes")
        if (
            not isinstance(hashes, dict)
            or any(
                not isinstance(pst_sn, str)
                or not pst_sn.isdigit()
                or not isinstance(content_hash, str)
                or CONTENT_HASH_RE.fullmatch(content_hash) is None
                for pst_sn, content_hash in hashes.items()
            )
        ):
            raise IngestionError("checkpoint_invalid")
        for field in ("lastCleanBatchId", "lastCompleteListBatchId"):
            batch_id = state.get(field)
            if batch_id is not None and (not isinstance(batch_id, str) or BATCH_ID_RE.fullmatch(batch_id) is None):
                raise IngestionError("checkpoint_invalid")
        complete = state.get("completeListObserved", False)
        observed = state.get("lastObservedPstSns")
        if not isinstance(complete, bool) or (
            observed is not None
            and (
                not isinstance(observed, list)
                or len(observed) != len(set(observed))
                or any(not isinstance(item, str) or not item.isdigit() for item in observed)
            )
        ):
            raise IngestionError("checkpoint_invalid")
        if complete and observed is None:
            raise IngestionError("checkpoint_invalid")
    return value


def _recover_stages(batches_root: Path) -> None:
    for path in batches_root.iterdir():
        if not path.name.startswith(".stage-"):
            continue
        if not base._is_private_mode(path, "directory"):
            raise IngestionError("staging_invalid")
        shutil.rmtree(path)
    base._fsync_directory(batches_root)


def _recover_atomic_temps(root: Path) -> None:
    known_prefixes = (".checkpoint.json.", ".handoff.json.")
    for path in root.iterdir():
        if not path.name.endswith(".tmp") or not path.name.startswith(known_prefixes):
            continue
        if not base._is_private_mode(path, "file"):
            raise IngestionError("state_recovery_invalid")
        path.unlink()
    base._fsync_directory(root)


def _stage(root: Path) -> Path:
    path = root / "batches" / f".stage-{uuid.uuid4().hex}"
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def _write_normalized(
    stage: Path,
    foundation: ModuleType,
    source: SourceSpec,
    item: Any,
    detail_body: bytes,
    detail_type: str,
    now: Callable[[], str],
) -> dict[str, Any]:
    detail_html = base._decode_html(detail_body, detail_type)
    raw_path = stage / "raw" / "details" / source.source_id / f"{item.pst_sn}.html"
    base._write_stage_file(raw_path, detail_body)
    detail = foundation.DetailProbe(
        board_id=source.board_id,
        category=str(source.board.get("category", "unknown")),
        pst_sn=str(item.pst_sn),
        title=str(item.title),
        url=str(item.url),
        status="ok",
        elapsed_ms=None,
        body_chars=0,
        attachment_count=0,
        attachments=[],
        list_item=item,
    )
    soup = foundation.BeautifulSoup(detail_html, "lxml")
    body_text = foundation.extract_body_text(soup)
    attachments = foundation.extract_attachments(detail_html, str(item.url))
    detail.body_chars = len(body_text)
    detail.attachment_count = len(attachments)
    detail.attachments = attachments
    detail.raw_html_sha256 = base._sha256(detail_body)
    normalized_path = foundation.write_normalized_notice(stage, source.board, detail, body_text, attachments, now(), raw_path)
    try:
        return json.loads(normalized_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise IngestionError("normalization_invalid") from error


def _run_source(
    stage: Path,
    foundation: ModuleType,
    source: SourceSpec,
    *,
    resolver: Callable[[str], list[str]],
    transport: Callable[[str, str, str, str], HttpResponse],
    sleep: Callable[[float], None],
    now: Callable[[], str],
) -> SourceOutcome:
    network = SourceNetworkClient(source=source, resolver=resolver, transport=transport, sleep=sleep)
    robots = SourceRobotsPolicy(network)
    try:
        list_url = foundation.list_url(source.board_id, page_itm=10)
        robots.ensure_allowed(list_url, "list")
        list_body, list_type = network.fetch(list_url, "list", robots.ensure_allowed)
        list_html = base._decode_html(list_body, list_type)
        items, _row_scoped, _fallback = foundation.parse_list_items(list_html, list_url, source.board_id)
    except (IngestionError, ValueError, UnicodeError, KeyError):
        return SourceOutcome(source, "failed", (), (), (), ("source_unavailable",))

    listed = tuple(sorted({str(item.pst_sn) for item in items if str(item.pst_sn).isdigit()}))
    selected = items[: source.max_details]
    base._write_stage_file(stage / "raw" / "lists" / f"{source.source_id}.html", list_body)
    try:
        for item in selected:
            robots.ensure_allowed(str(item.url), "detail")
    except IngestionError:
        return SourceOutcome(source, "failed", tuple(str(item.pst_sn) for item in selected), listed, (), ("source_unavailable",))

    normalized: list[dict[str, Any]] = []
    failures: list[str] = []
    for item in selected:
        if not str(item.pst_sn).isdigit():
            failures.append("detail_unavailable")
            continue
        try:
            body, content_type = network.fetch(str(item.url), "detail", robots.ensure_allowed)
            normalized.append(_write_normalized(stage, foundation, source, item, body, content_type, now))
        except (IngestionError, OSError, ValueError, KeyError, UnicodeError):
            failures.append("detail_unavailable")
    if selected and not normalized:
        result = "failed"
    elif failures:
        result = "partial"
    else:
        result = "clean"
    return SourceOutcome(
        source,
        result,
        tuple(str(item.pst_sn) for item in selected),
        listed,
        tuple(normalized),
        tuple(sorted(set(failures))),
    )


def _write_incremental_normalized(
    stage: Path,
    foundation: ModuleType,
    source: IncrementalSourceSpec,
    board: dict[str, Any],
    adapter: Any,
    item: Any,
    detail_body: bytes,
    detail_type: str,
    now: Callable[[], str],
) -> dict[str, Any]:
    raw_path = stage / "raw" / "details" / source.source_id / f"{item.pst_sn}.html"
    base._write_stage_file(raw_path, detail_body)
    detail_html = base._decode_html(detail_body, detail_type)
    parsed = adapter.parse_detail_html(detail_html, item=item)
    foundation_item = foundation.ListItem(
        row_index=item.list_position,
        board_id=item.board_id,
        pst_sn=item.pst_sn,
        url=item.detail_url,
        title=item.title,
        notice_no=item.notice_no,
        campus=item.campus_label,
        author=item.author_label,
        published_at=parsed.published_at_override or item.published_at,
        application_period_start=item.application_period_start,
        application_period_end=item.application_period_end,
        views=item.views,
        is_pinned=item.pinned,
        parse_source=item.parse_source,
    )
    attachments = [
        foundation.AttachmentProbe(**dict(attachment))
        for attachment in parsed.attachments
    ]
    detail = foundation.DetailProbe(
        board_id=source.board_id,
        category=adapter.category,
        pst_sn=item.pst_sn,
        title=item.title,
        url=item.detail_url,
        status="ok",
        elapsed_ms=None,
        body_chars=len(parsed.body_text),
        attachment_count=len(attachments),
        attachments=attachments,
        list_item=foundation_item,
        raw_html_sha256=base._sha256(detail_body),
    )
    normalized_path = foundation.write_normalized_notice(
        stage,
        board,
        detail,
        parsed.body_text,
        attachments,
        now(),
        raw_path,
    )
    try:
        normalized = json.loads(normalized_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise IngestionError("normalization_invalid") from error
    if (
        not isinstance(normalized, dict)
        or normalized.get("pstSn") != item.pst_sn
        or not isinstance(normalized.get("contentHash"), str)
        or CONTENT_HASH_RE.fullmatch(normalized["contentHash"]) is None
        or "metadataFingerprint" in normalized
        or "observationHash" in normalized
    ):
        raise IngestionError("normalization_invalid")
    return normalized


def _run_incremental_source(
    stage: Path,
    foundation: ModuleType,
    source: IncrementalSourceSpec,
    *,
    prior_state: IncrementalSourceState | None,
    confirm_bootstrap: bool,
    request_budget: RequestBudget,
    registry_schema: str,
    maximum_run_http_requests: int,
    resolver: Callable[[str], list[str]],
    transport: Callable[[str, str, str, str], HttpResponse],
    sleep: Callable[[float], None],
    now: Callable[[], str],
    board: dict[str, Any] | None = None,
) -> IncrementalSourceOutcome:
    adapter = make_board_adapter(source.board_id, foundation)
    board_value = board or {
        "boardId": source.board_id,
        "name": adapter.board_name,
        "category": adapter.category,
        "priority": None,
        "aliasBoardIds": [],
    }
    request_budget.begin_source(source.maximum_source_http_requests)
    network = SourceNetworkClient(
        source=source,
        resolver=resolver,
        transport=transport,
        sleep=sleep,
        request_budget=request_budget,
    )
    robots = SourceRobotsPolicy(network)
    raw_pages: dict[int, dict[str, Any]] = {}

    def fetch_page(page_index: int) -> Any:
        try:
            list_url = adapter.build_list_url(page_index, page_size=source.page_size)
            robots.ensure_allowed(list_url, "list")
            body, content_type = network.fetch(
                list_url,
                "list",
                robots.ensure_allowed,
            )
            raw_path = (
                stage
                / "raw"
                / "lists"
                / source.source_id
                / f"page-{page_index:04d}.html"
            )
            base._write_stage_file(raw_path, body)
            raw_pages[page_index] = {
                "pageIndex": page_index,
                "rawPath": raw_path.relative_to(stage).as_posix(),
                "rawSha256": base._sha256(body),
                "parsedRowCount": 0,
                "diagnostics": [],
            }
            page = adapter.parse_list_page(
                base._decode_html(body, content_type),
                page_index=page_index,
            )
            raw_pages[page_index]["parsedRowCount"] = len(page.items)
            raw_pages[page_index]["diagnostics"] = list(page.diagnostics)
            return page
        except IncrementalCollectionError as error:
            if page_index in raw_pages:
                raw_pages[page_index]["diagnostics"] = [error.code]
            raise
        except IngestionError as error:
            if page_index in raw_pages:
                raw_pages[page_index]["diagnostics"] = [error.code]
            raise IncrementalCollectionError(error.code) from error
        except (OSError, ValueError, KeyError, TypeError, UnicodeError) as error:
            if page_index in raw_pages:
                raw_pages[page_index]["diagnostics"] = [
                    "list_page_unavailable"
                ]
            raise IncrementalCollectionError("list_page_unavailable") from error

    plan = scan_list_pages(
        source_spec=source,
        prior_state=prior_state,
        confirm_bootstrap=confirm_bootstrap,
        fetch_page=fetch_page,
        physical_request_count=lambda: request_budget.source_used,
    )
    detail_outcomes: list[DetailOutcome] = []
    normalized_notices: list[dict[str, Any]] = []
    for item in plan.selected_items:
        try:
            robots.ensure_allowed(item.detail_url, "detail")
            body, content_type = network.fetch(
                item.detail_url,
                "detail",
                robots.ensure_allowed,
            )
            normalized = _write_incremental_normalized(
                stage,
                foundation,
                source,
                board_value,
                adapter,
                item,
                body,
                content_type,
                now,
            )
            normalized_notices.append(normalized)
            detail_outcomes.append(
                DetailOutcome(
                    pst_sn=item.pst_sn,
                    state="normalized",
                    content_hash=normalized["contentHash"],
                    observation_hash=observation_hash(normalized),
                    failure_code=None,
                )
            )
        except (
            IncrementalCollectionError,
            IngestionError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            UnicodeError,
        ):
            detail_outcomes.append(
                DetailOutcome(
                    pst_sn=item.pst_sn,
                    state="failed",
                    content_hash=None,
                    observation_hash=None,
                    failure_code="detail_unavailable",
                )
            )

    scan_result, next_state = finalize_source_scan(
        plan,
        tuple(detail_outcomes),
        prior_state,
        UNBOUND_BATCH_ID,
        now(),
        registry_schema=registry_schema,
        maximum_run_http_requests=maximum_run_http_requests,
    )
    receipt = dict(scan_result.receipt)
    receipt.pop("completedAt", None)
    receipt["physicalRequestCount"] = request_budget.source_used
    receipt["listPages"] = [
        raw_pages[index]
        for index in sorted(raw_pages)
    ]
    scan_result = replace(
        scan_result,
        physical_request_count=request_budget.source_used,
        receipt=receipt,
        receipt_hash=base._sha256(base._canonical_json(receipt)),
    )
    return IncrementalSourceOutcome(
        source=source,
        result=scan_result.state,
        normalized=tuple(normalized_notices),
        scan_result=scan_result,
        next_state=next_state,
    )


def _incremental_receipt_identity(
    outcomes: list[IncrementalSourceOutcome],
) -> list[dict[str, Any]]:
    """Return the aggregate identity payload without its circular batch field."""

    receipts: list[dict[str, Any]] = []
    for outcome in sorted(outcomes, key=lambda item: item.source.source_id):
        receipt = dict(outcome.scan_result.receipt)
        receipt.pop("batchId", None)
        receipts.append(receipt)
    return receipts


def _incremental_batch_id(outcomes: list[IncrementalSourceOutcome]) -> str:
    return "batch-" + base._sha256(
        base._canonical_json(_incremental_receipt_identity(outcomes))
    )


def _state_without_run_metadata(
    state: IncrementalSourceState | None,
) -> tuple[Any, ...] | None:
    if state is None:
        return None
    return (
        state.board_id,
        state.bootstrap_completed,
        state.coverage_start_pst_sn,
        state.frontier_pst_sns,
        state.pending_pst_sns,
        state.source_notice_content_hashes,
        state.source_notice_observation_hashes,
        state.source_notice_metadata_fingerprints,
    )


def _bind_incremental_outcomes(
    outcomes: list[IncrementalSourceOutcome],
    checkpoint: IncrementalCheckpoint,
    batch_id: str,
) -> list[IncrementalSourceOutcome]:
    """Bind every source receipt and persisted transition to one aggregate ID."""

    bound: list[IncrementalSourceOutcome] = []
    for outcome in outcomes:
        receipt = dict(outcome.scan_result.receipt)
        receipt["batchId"] = batch_id
        scan_result = replace(
            outcome.scan_result,
            receipt=receipt,
            receipt_hash=base._sha256(base._canonical_json(receipt)),
        )
        prior_state = checkpoint.sources.get(outcome.source.source_id)
        next_state = outcome.next_state
        if (
            next_state is not None
            and _state_without_run_metadata(next_state)
            == _state_without_run_metadata(prior_state)
        ):
            next_state = prior_state
        elif next_state is not None:
            next_state = replace(
                next_state,
                last_clean_batch_id=(
                    batch_id
                    if outcome.result == "clean"
                    else next_state.last_clean_batch_id
                ),
                last_successful_batch_id=(
                    batch_id
                    if outcome.normalized
                    else next_state.last_successful_batch_id
                ),
            )
        bound.append(
            replace(
                outcome,
                scan_result=scan_result,
                next_state=next_state,
            )
        )
    return bound


def _incremental_source_state_value(
    state: IncrementalSourceState,
) -> dict[str, Any]:
    return {
        "boardId": state.board_id,
        "bootstrapCompleted": state.bootstrap_completed,
        "coverageStartPstSn": state.coverage_start_pst_sn,
        "frontierPstSns": list(state.frontier_pst_sns),
        "pendingPstSns": list(state.pending_pst_sns),
        "sourceNoticeContentHashes": state.source_notice_content_hashes,
        "sourceNoticeObservationHashes": state.source_notice_observation_hashes,
        "sourceNoticeMetadataFingerprints": (
            state.source_notice_metadata_fingerprints
        ),
        "lastCleanBatchId": state.last_clean_batch_id,
        "lastSuccessfulBatchId": state.last_successful_batch_id,
        "lastScanCompletedAt": state.last_scan_completed_at,
        "lastScanPageCount": state.last_scan_page_count,
    }


def _incremental_checkpoint_value(
    checkpoint: IncrementalCheckpoint,
    outcomes: list[IncrementalSourceOutcome],
) -> dict[str, Any]:
    states = dict(checkpoint.sources)
    for outcome in outcomes:
        if outcome.next_state is not None:
            states[outcome.source.source_id] = outcome.next_state
    return {
        "schemaVersion": CHECKPOINT_V2_SCHEMA,
        "institutionId": INSTITUTION_ID,
        "sources": {
            source_id: _incremental_source_state_value(states[source_id])
            for source_id in sorted(states)
        },
    }


def _incremental_handoff(
    outcomes: list[IncrementalSourceOutcome],
    batch_id: str,
) -> dict[str, Any]:
    sources: list[dict[str, Any]] = []
    for outcome in sorted(outcomes, key=lambda item: item.source.source_id):
        scan = outcome.scan_result
        observations = [
            *(
                _observation(pst_sn, "observed_new")
                for pst_sn in scan.observed_new_pst_sns
            ),
            *(
                _observation(pst_sn, "observed_changed")
                for pst_sn in scan.observed_changed_pst_sns
            ),
            *(
                _observation(pst_sn, "observed_unchanged_revalidated")
                for pst_sn in scan.observed_unchanged_revalidated_pst_sns
            ),
        ]
        normalized = set(scan.normalized_pst_sns)
        observations.extend(
            _observation(pst_sn, "stale_unverified")
            for pst_sn in scan.selected_pst_sns
            if pst_sn not in normalized
        )
        if outcome.result == "failed" and not observations:
            observations.append(_observation(None, "stale_unverified"))
        sources.append(
            {
                "sourceId": outcome.source.source_id,
                "boardId": outcome.source.board_id,
                "completeListObserved": False,
                "observations": observations,
            }
        )
    return {
        "schemaVersion": HANDOFF_V2_SCHEMA,
        "institutionId": INSTITUTION_ID,
        "batchId": batch_id,
        "sources": sources,
    }


def _write_incremental_manifest(
    stage: Path,
    batch_id: str,
    outcomes: list[IncrementalSourceOutcome],
    changed_count: int,
) -> list[dict[str, Any]]:
    receipts = [
        dict(outcome.scan_result.receipt)
        for outcome in sorted(outcomes, key=lambda item: item.source.source_id)
    ]
    sources = [
        {
            "sourceId": outcome.source.source_id,
            "boardId": outcome.source.board_id,
            "status": outcome.result,
            "attemptedNoticeCount": len(outcome.scan_result.selected_pst_sns),
            "successfulNoticeCount": len(outcome.normalized),
            "failureReasonCodes": list(outcome.scan_result.failure_codes),
            "normalizedPaths": [
                f"normalized/notices/{value['noticeId']}.json"
                for value in sorted(
                    outcome.normalized,
                    key=lambda row: row["noticeId"],
                )
            ],
        }
        for outcome in sorted(outcomes, key=lambda item: item.source.source_id)
    ]
    manifest = {
        "schemaVersion": MANIFEST_V2_SCHEMA,
        "batchId": batch_id,
        "status": _result(outcomes).result,
        "institutionId": INSTITUTION_ID,
        "sourceCount": len(outcomes),
        "noticeCount": sum(len(item.normalized) for item in outcomes),
        "changedNoticeCount": changed_count,
        "eligibleForDownstream": False,
        "observationOnly": True,
        "receipt": receipts,
        "sources": sources,
    }
    base._write_stage_file(
        stage / "manifest.json",
        base._canonical_json(manifest) + b"\n",
    )
    return receipts


def _batch_receipt(outcomes: list[SourceOutcome]) -> list[dict[str, Any]]:
    """Canonical receipt binds the batch to its selected sources and outcomes."""

    return [
        {
            "sourceId": outcome.source.source_id,
            "boardId": outcome.source.board_id,
            "result": outcome.result,
            "selectedPstSns": list(outcome.selected_pst_sns),
            "listedPstSns": list(outcome.listed_pst_sns),
            "normalizedNoticeContentHashes": [
                {"pstSn": str(value["pstSn"]), "contentHash": str(value["contentHash"])}
                for value in sorted(outcome.normalized, key=lambda value: str(value["pstSn"]))
            ],
        }
        for outcome in sorted(outcomes, key=lambda outcome: outcome.source.source_id)
    ]


def _batch_id(receipt: list[dict[str, Any]]) -> str:
    return f"batch-{base._sha256(base._canonical_json(receipt))}"


def _observation(pst_sn: str | None, observation_state: str) -> dict[str, Any]:
    value: dict[str, Any] = {
        "observationState": observation_state,
        "authoritative": False,
        "downstreamEligibleForCancellation": False,
    }
    if pst_sn is not None:
        value["pstSn"] = pst_sn
    return value


def _make_handoff(outcomes: list[SourceOutcome], checkpoint: dict[str, Any]) -> dict[str, Any]:
    previous = checkpoint["sourceStates"]
    sources: list[dict[str, Any]] = []
    for outcome in outcomes:
        observed = sorted(str(value["pstSn"]) for value in outcome.normalized)
        states = [_observation(value, "observed") for value in observed]
        if outcome.result == "failed":
            states.append(_observation(None, "stale_unverified"))
        elif outcome.result == "partial":
            states.extend(
                _observation(value, "stale_unverified")
                for value in outcome.selected_pst_sns
                if value not in observed
            )
        if outcome.result == "clean" and outcome.source.complete_list_snapshot:
            previous_state = previous.get(outcome.source.source_id, {})
            prior = previous_state.get("lastObservedPstSns")
            if previous_state.get("completeListObserved") is True and isinstance(prior, list):
                states.extend(
                    _observation(value, "missing_unverified")
                    for value in sorted({str(item) for item in prior} - set(outcome.listed_pst_sns))
                )
        sources.append(
            {
                "sourceId": outcome.source.source_id,
                "boardId": outcome.source.board_id,
                "completeListObserved": outcome.result == "clean" and outcome.source.complete_list_snapshot,
                "observations": states,
            }
        )
    return {"schemaVersion": HANDOFF_SCHEMA, "institutionId": INSTITUTION_ID, "sources": sources}


def _next_checkpoint(checkpoint: dict[str, Any], outcomes: list[SourceOutcome], batch_id: str | None) -> dict[str, Any]:
    next_value = {**checkpoint, "sourceStates": {key: dict(value) for key, value in checkpoint["sourceStates"].items()}}
    for outcome in outcomes:
        if outcome.result == "failed":
            continue
        current = dict(next_value["sourceStates"].get(outcome.source.source_id, {}))
        hashes = dict(current.get("sourceNoticeContentHashes", {}))
        hashes.update({str(value["pstSn"]): str(value["contentHash"]) for value in outcome.normalized})
        current["boardId"] = outcome.source.board_id
        current["sourceNoticeContentHashes"] = hashes
        if outcome.result == "clean":
            current["lastCleanBatchId"] = batch_id
            if outcome.source.complete_list_snapshot:
                current["lastCompleteListBatchId"] = batch_id
                current["completeListObserved"] = True
                current["lastObservedPstSns"] = list(outcome.listed_pst_sns)
        next_value["sourceStates"][outcome.source.source_id] = current
    return next_value


def _changed_count(checkpoint: dict[str, Any], outcomes: list[SourceOutcome]) -> int:
    total = 0
    for outcome in outcomes:
        previous = checkpoint["sourceStates"].get(outcome.source.source_id, {}).get("sourceNoticeContentHashes", {})
        total += sum(previous.get(str(value["pstSn"])) != value["contentHash"] for value in outcome.normalized)
    return total


def _write_manifest(
    stage: Path,
    batch_id: str,
    receipt: list[dict[str, Any]],
    outcomes: list[SourceOutcome],
    changed_count: int,
) -> None:
    source_values = []
    for outcome in outcomes:
        source_values.append(
            {
                "sourceId": outcome.source.source_id,
                "boardId": outcome.source.board_id,
                "status": outcome.result,
                "attemptedNoticeCount": len(outcome.selected_pst_sns),
                "successfulNoticeCount": len(outcome.normalized),
                "failureReasonCodes": list(outcome.failure_codes),
                "normalizedPaths": [
                    f"normalized/notices/{value['noticeId']}.json" for value in sorted(outcome.normalized, key=lambda row: row["noticeId"])
                ],
            }
        )
    manifest = {
        "schemaVersion": MANIFEST_SCHEMA,
        "batchId": batch_id,
        "status": _result(outcomes).result,
        "institutionId": INSTITUTION_ID,
        "sourceCount": len(outcomes),
        "noticeCount": sum(len(item.normalized) for item in outcomes),
        "changedNoticeCount": changed_count,
        "eligibleForDownstream": False,
        "observationOnly": True,
        "receipt": receipt,
        "sources": source_values,
    }
    base._write_stage_file(stage / "manifest.json", base._canonical_json(manifest) + b"\n")


def _fsync_staged_directories(stage: Path) -> None:
    for current, _directories, _files in os.walk(stage, topdown=False):
        base._fsync_directory(Path(current))


def _validate_private_batch_tree(root: Path) -> None:
    try:
        item = root.lstat()
        if (
            stat.S_ISLNK(item.st_mode)
            or not stat.S_ISDIR(item.st_mode)
            or stat.S_IMODE(item.st_mode) != 0o700
        ):
            raise IngestionError("batch_not_private")
        for child in root.iterdir():
            child_item = child.lstat()
            if stat.S_ISLNK(child_item.st_mode):
                raise IngestionError("batch_not_private")
            if stat.S_ISDIR(child_item.st_mode):
                _validate_private_batch_tree(child)
            elif (
                not stat.S_ISREG(child_item.st_mode)
                or stat.S_IMODE(child_item.st_mode) != 0o600
            ):
                raise IngestionError("batch_not_private")
    except OSError as error:
        raise IngestionError("batch_not_private") from error


def _publish_batch(
    root: Path,
    stage: Path,
    batch_id: str,
    receipt: list[dict[str, Any]],
    manifest_schema: str = MANIFEST_SCHEMA,
) -> bool:
    batches = root / "batches"
    target = batches / batch_id
    base._secure_tree(stage)
    if target.exists():
        _validate_private_batch_tree(target)
        if not base._is_private_mode(target, "directory") or not base._is_private_mode(target / "manifest.json", "file"):
            raise IngestionError("batch_not_private")
        try:
            existing_manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise IngestionError("batch_invalid") from error
        if (
            not isinstance(existing_manifest, dict)
            or existing_manifest.get("schemaVersion") != manifest_schema
            or existing_manifest.get("batchId") != batch_id
            or existing_manifest.get("receipt") != receipt
        ):
            raise IngestionError("batch_invalid")
        base._cleanup_stage(stage)
        return False
    _fsync_staged_directories(stage)
    os.replace(stage, target)
    base._fsync_directory(batches)
    return True


def _run_v1_ingestion(
    *,
    foundation_root: str,
    state_root: str,
    source_registry: str,
    source_ids: tuple[str, ...] = (),
    confirm_live: bool,
    resolver: Callable[[str], list[str]] = base._system_resolver,
    transport: Callable[[str, str, str, str], HttpResponse] = base._real_transport,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], str] = base._now_utc_iso,
) -> IngestionResult:
    if not confirm_live:
        raise IngestionError("argument_invalid")
    foundation_path = base._require_absolute_existing_directory(foundation_root, code="foundation_root_invalid")
    registry_path = _private_registry_path(source_registry)
    all_sources = _load_source_registry(registry_path, foundation_path, ())
    sources = _load_source_registry(registry_path, foundation_path, source_ids)
    root = _prepare_state_root_for_lock(state_root)
    with _RunLock(root):
        _assert_state_root_version(str(root), REGISTRY_SCHEMA)
        batches_root = _prepare_batches_root(root)
        _recover_stages(batches_root)
        _recover_atomic_temps(root)
        checkpoint = _load_checkpoint(root, all_sources)
        foundation = base._load_foundation(foundation_path)
        stage = _stage(root)
        try:
            outcomes = [
                _run_source(stage, foundation, source, resolver=resolver, transport=transport, sleep=sleep, now=now)
                for source in sources
            ]
            preliminary = _result(outcomes)
            handoff = _make_handoff(outcomes, checkpoint)
            batch_id: str | None = None
            changed_count = _changed_count(checkpoint, outcomes)
            if preliminary.result != "failed":
                receipt = _batch_receipt(outcomes)
                batch_id = _batch_id(receipt)
                _write_manifest(stage, batch_id, receipt, outcomes, changed_count)
                batch_created = _publish_batch(root, stage, batch_id, receipt)
                next_checkpoint = _next_checkpoint(checkpoint, outcomes, batch_id)
                # The handoff must describe the checkpoint predecessor.  Write it
                # first so a crash cannot consume a missing_unverified transition.
                base._atomic_write(root / "handoff.json", base._canonical_json(handoff) + b"\n")
                if next_checkpoint != checkpoint:
                    base._atomic_write(root / "checkpoint.json", base._canonical_json(next_checkpoint) + b"\n")
                elif not batch_created:
                    changed_count = 0
            else:
                base._cleanup_stage(stage)
                changed_count = 0
                base._atomic_write(root / "handoff.json", base._canonical_json(handoff) + b"\n")
            return _result(outcomes, changed_count)
        except IngestionError:
            base._cleanup_stage(stage)
            raise
        except (OSError, ValueError, KeyError, UnicodeError) as error:
            base._cleanup_stage(stage)
            raise IngestionError("ingestion_failed") from error


def _run_v2_ingestion(
    *,
    foundation_root: str,
    state_root: str,
    source_registry: str,
    source_ids: tuple[str, ...],
    confirm_live: bool,
    confirm_bootstrap: bool,
    resolver: Callable[[str], list[str]],
    transport: Callable[[str, str, str, str], HttpResponse],
    sleep: Callable[[float], None],
    now: Callable[[], str],
) -> IngestionResult:
    if not confirm_live:
        raise IngestionError("argument_invalid")
    foundation_path = base._require_absolute_existing_directory(
        foundation_root,
        code="foundation_root_invalid",
    )
    try:
        registry = load_incremental_registry(source_registry)
    except IncrementalCollectionError as error:
        raise IngestionError("source_registry_invalid") from error
    sources = _selected_incremental_sources(registry.sources, source_ids)
    _assert_state_root_version(state_root, REGISTRY_V2_SCHEMA)

    checkpoint_root = base._validate_state_root_path(state_root)
    checkpoint = _load_incremental_checkpoint(checkpoint_root, registry)
    if (
        confirm_bootstrap is not True
        and any(
            source.source_id not in checkpoint.sources
            or not checkpoint.sources[source.source_id].bootstrap_completed
            for source in sources
        )
    ):
        raise IngestionError("bootstrap_confirmation_required")

    root = _prepare_state_root_for_lock(state_root)
    with _RunLock(root):
        _assert_state_root_version(str(root), REGISTRY_V2_SCHEMA)
        batches_root = _prepare_batches_root(root)
        _recover_stages(batches_root)
        _recover_atomic_temps(root)
        checkpoint = _load_incremental_checkpoint(root, registry)
        if (
            confirm_bootstrap is not True
            and any(
                source.source_id not in checkpoint.sources
                or not checkpoint.sources[source.source_id].bootstrap_completed
                for source in sources
            )
        ):
            raise IngestionError("bootstrap_confirmation_required")
        foundation = base._load_foundation(foundation_path)
        canonical_boards = _canonical_boards(foundation_path)
        budget = RequestBudget(run_limit=registry.maximum_run_http_requests)
        stage = _stage(root)
        try:
            outcomes = [
                _run_incremental_source(
                    stage,
                    foundation,
                    source,
                    prior_state=checkpoint.sources.get(source.source_id),
                    confirm_bootstrap=confirm_bootstrap,
                    request_budget=budget,
                    registry_schema=REGISTRY_V2_SCHEMA,
                    maximum_run_http_requests=(
                        registry.maximum_run_http_requests
                    ),
                    resolver=resolver,
                    transport=transport,
                    sleep=sleep,
                    now=now,
                    board=canonical_boards[source.board_id],
                )
                for source in sources
            ]
            changed_count = sum(
                len(outcome.scan_result.observed_new_pst_sns)
                + len(outcome.scan_result.observed_changed_pst_sns)
                for outcome in outcomes
            )
            batch_id = _incremental_batch_id(outcomes)
            outcomes = _bind_incremental_outcomes(
                outcomes,
                checkpoint,
                batch_id,
            )
            receipts = _write_incremental_manifest(
                stage,
                batch_id,
                outcomes,
                changed_count,
            )
            _publish_batch(
                root,
                stage,
                batch_id,
                receipts,
                MANIFEST_V2_SCHEMA,
            )
            handoff = _incremental_handoff(outcomes, batch_id)
            base._atomic_write(
                root / "handoff.json",
                base._canonical_json(handoff) + b"\n",
            )
            previous_checkpoint = _incremental_checkpoint_value(
                checkpoint,
                [],
            )
            next_checkpoint = _incremental_checkpoint_value(
                checkpoint,
                outcomes,
            )
            if next_checkpoint != previous_checkpoint:
                base._atomic_write(
                    root / "checkpoint.json",
                    base._canonical_json(next_checkpoint) + b"\n",
                )
            return _result(outcomes, changed_count)
        except IncrementalCollectionError as error:
            raise IngestionError(error.code) from error
        except IngestionError:
            raise
        except (OSError, ValueError, KeyError, TypeError, UnicodeError) as error:
            raise IngestionError("ingestion_failed") from error
        finally:
            base._cleanup_stage(stage)


def run_ingestion(
    *,
    foundation_root: str,
    state_root: str,
    source_registry: str,
    source_ids: tuple[str, ...] = (),
    confirm_live: bool,
    confirm_bootstrap: bool = False,
    resolver: Callable[[str], list[str]] = base._system_resolver,
    transport: Callable[[str, str, str, str], HttpResponse] = base._real_transport,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], str] = base._now_utc_iso,
) -> IngestionResult:
    if not confirm_live:
        raise IngestionError("argument_invalid")
    registry_path = _private_registry_path(source_registry)
    schema_version = _registry_schema(registry_path)
    if schema_version == REGISTRY_SCHEMA:
        if confirm_bootstrap:
            raise IngestionError("argument_invalid")
        _assert_state_root_version(state_root, REGISTRY_SCHEMA)
        return _run_v1_ingestion(
            foundation_root=foundation_root,
            state_root=state_root,
            source_registry=source_registry,
            source_ids=source_ids,
            confirm_live=confirm_live,
            resolver=resolver,
            transport=transport,
            sleep=sleep,
            now=now,
        )
    if schema_version == REGISTRY_V2_SCHEMA:
        return _run_v2_ingestion(
            foundation_root=foundation_root,
            state_root=state_root,
            source_registry=source_registry,
            source_ids=source_ids,
            confirm_live=confirm_live,
            confirm_bootstrap=confirm_bootstrap,
            resolver=resolver,
            transport=transport,
            sleep=sleep,
            now=now,
        )
    raise IngestionError("source_registry_invalid")


class _RedactedArgumentParser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        raise IngestionError("argument_invalid")


def _argument_parser() -> argparse.ArgumentParser:
    parser = _RedactedArgumentParser()
    commands = parser.add_subparsers(dest="command", parser_class=_RedactedArgumentParser)
    run = commands.add_parser("run")
    run.add_argument("--foundation-root", required=True)
    run.add_argument("--state-root", required=True)
    run.add_argument("--source-registry", required=True)
    run.add_argument("--source-id", action="append", default=[])
    run.add_argument("--confirm-live", action="store_true")
    run.add_argument("--confirm-bootstrap", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = _argument_parser().parse_args(argv)
        if args.command != "run":
            raise IngestionError("argument_invalid")
        result = run_ingestion(
            foundation_root=args.foundation_root,
            state_root=args.state_root,
            source_registry=args.source_registry,
            source_ids=tuple(args.source_id),
            confirm_live=args.confirm_live,
            confirm_bootstrap=args.confirm_bootstrap,
        )
        if result.exit_code in {0, 2}:
            print(result.stdout_json())
        else:
            print("Route S ingestion failed.", file=sys.stderr)
        return result.exit_code
    except KeyboardInterrupt:
        print("Route S ingestion failed.", file=sys.stderr)
        return 130
    except Exception:
        print("Route S ingestion failed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
