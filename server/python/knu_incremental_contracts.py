"""Strict contracts for Route S incremental collection state (v2 only)."""

from __future__ import annotations

import hashlib
import json
import re
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal


_PACKAGE_ROOT = (
    Path(__file__).resolve().parents[2] / "packages" / "noticepilot-knu-crawler"
)
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from noticepilot_published_notice_personal_config import (  # noqa: E402
    load_published_notice_personal_calendar_config,
)


REGISTRY_V2_SCHEMA = "noticepilot.routeS.sourceRegistry.v2"
CHECKPOINT_V2_SCHEMA = "noticepilot.routeS.repeatableCheckpoint.v2"
MANIFEST_V2_SCHEMA = "noticepilot.routeS.repeatableBatchManifest.v2"
HANDOFF_V2_SCHEMA = "noticepilot.routeS.observationHandoff.v2"
SCAN_RECEIPT_V1_SCHEMA = "noticepilot.routeS.sourceScanReceipt.v1"
PERSONAL_CALENDAR_CONFIG = load_published_notice_personal_calendar_config(
    _PACKAGE_ROOT / "configs/published_notice_personal_calendar.v0.2.json",
    _PACKAGE_ROOT / "configs/knu_board_registry.v0.2.json",
)
AUTHORIZED_BOARD_ORDER = PERSONAL_CALENDAR_CONFIG.canonical_board_ids
AUTHORIZED_BOARD_IDS = frozenset(AUTHORIZED_BOARD_ORDER)
INSTITUTION_ID = PERSONAL_CALENDAR_CONFIG.institution_id

_SOURCE_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_PST_SN_RE = re.compile(r"[0-9]+")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_BATCH_ID_RE = re.compile(r"batch-[0-9a-f]{64}")
_SYSTEM_SYMLINK_ALIASES = frozenset({Path("/var")})


class IncrementalCollectionError(Exception):
    """A non-diagnostic error safe for collection operator output."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ListItem:
    board_id: str
    pst_sn: str
    detail_url: str
    title: str
    notice_no: str | None
    campus_label: str | None
    author_label: str | None
    published_at: str | None
    application_period_start: str | None
    application_period_end: str | None
    views: str | None
    pinned: bool
    parse_source: str
    list_position: int


@dataclass(frozen=True, slots=True)
class ListPageResult:
    board_id: str
    page_index: int
    items: tuple[ListItem, ...]
    has_next_page: bool
    next_page_index: int | None
    diagnostics: tuple[str, ...]
    terminal_evidence: bool = False


@dataclass(frozen=True, slots=True)
class ParsedDetail:
    body_text: str
    attachments: tuple[dict[str, object], ...]
    published_at_override: str | None


@dataclass(frozen=True, slots=True)
class IncrementalSourceSpec:
    source_id: str
    board_id: str
    mode: Literal["incremental"]
    complete_list_snapshot: Literal[False]
    page_size: int
    maximum_pages: int
    maximum_notices: int
    maximum_source_http_requests: int
    frontier_window_size: int


@dataclass(frozen=True, slots=True)
class IncrementalRegistry:
    institution_id: str
    sources: tuple[IncrementalSourceSpec, ...]
    maximum_run_http_requests: int


@dataclass(frozen=True, slots=True)
class IncrementalSourceState:
    board_id: str
    bootstrap_completed: bool
    coverage_start_pst_sn: str | None
    frontier_pst_sns: tuple[str, ...]
    pending_pst_sns: tuple[str, ...]
    source_notice_content_hashes: dict[str, str]
    source_notice_observation_hashes: dict[str, str]
    source_notice_metadata_fingerprints: dict[str, str]
    last_clean_batch_id: str | None
    last_successful_batch_id: str | None
    last_scan_completed_at: str | None
    last_scan_page_count: int


@dataclass(frozen=True, slots=True)
class IncrementalCheckpoint:
    institution_id: str
    sources: dict[str, IncrementalSourceState]


@dataclass(frozen=True, slots=True)
class DetailOutcome:
    pst_sn: str
    state: Literal["normalized", "failed"]
    content_hash: str | None
    observation_hash: str | None
    failure_code: str | None


@dataclass(frozen=True, slots=True)
class SourceScanResult:
    source_id: str
    board_id: str
    mode: Literal["bootstrap", "incremental"]
    state: Literal["clean", "partial", "failed"]
    stop_reason: str
    page_count: int
    physical_request_count: int
    listed_pst_sns: tuple[str, ...]
    selected_pst_sns: tuple[str, ...]
    pending_pst_sns: tuple[str, ...]
    prior_frontier_pst_sns: tuple[str, ...]
    next_frontier_pst_sns: tuple[str, ...]
    encountered_boundary_pst_sn: str | None
    boundary_encountered: bool
    failure_codes: tuple[str, ...]
    normalized_pst_sns: tuple[str, ...]
    observed_new_pst_sns: tuple[str, ...]
    observed_changed_pst_sns: tuple[str, ...]
    observed_unchanged_revalidated_pst_sns: tuple[str, ...]
    content_hashes: dict[str, str]
    observation_hashes: dict[str, str]
    metadata_fingerprints: dict[str, str]
    receipt: dict[str, object]
    receipt_hash: str


def _canonical_hash(value: object) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _require_keys(value: Mapping[str, object], expected: set[str], code: str) -> None:
    if set(value) != expected:
        raise IncrementalCollectionError(code)


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_private(path: Path, kind: str) -> bool:
    try:
        item = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(item.st_mode) or item.st_mode & 0o077:
        return False
    return stat.S_ISDIR(item.st_mode) if kind == "directory" else stat.S_ISREG(item.st_mode)


def _contains_symlink_component(path: Path) -> bool:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            item = current.lstat()
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(item.st_mode) and current not in _SYSTEM_SYMLINK_ALIASES:
            return True
    return False


def _reject_repository_local(path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    try:
        path.resolve().relative_to(repository_root)
    except ValueError:
        return
    raise IncrementalCollectionError("checkpoint_invalid")


def _load_json_path(path_value: str | Path, *, code: str) -> object:
    path = Path(path_value)
    if not path.is_absolute() or _contains_symlink_component(path):
        raise IncrementalCollectionError(code)
    _reject_repository_local(path)
    if not _is_private(path, "file") or path.parent.is_symlink() or not _is_private(path.parent, "directory"):
        raise IncrementalCollectionError(code)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise IncrementalCollectionError(code) from error


def _coerce_json(value: object, *, code: str) -> object:
    if isinstance(value, (str, Path)):
        return _load_json_path(value, code=code)
    return value


def load_incremental_registry(value: object) -> IncrementalRegistry:
    """Validate the v2 registry without accepting v1 or unknown authority."""

    raw = _coerce_json(value, code="incremental_registry_invalid")
    if not isinstance(raw, Mapping):
        raise IncrementalCollectionError("incremental_registry_invalid")
    _require_keys(raw, {"schemaVersion", "institutionId", "sources", "maximumRunHttpRequests"}, "incremental_registry_invalid")
    if raw.get("schemaVersion") != REGISTRY_V2_SCHEMA or raw.get("institutionId") != INSTITUTION_ID:
        raise IncrementalCollectionError("incremental_registry_invalid")
    raw_sources = raw.get("sources")
    run_limit = raw.get("maximumRunHttpRequests")
    if not isinstance(raw_sources, list) or not raw_sources or not _positive_int(run_limit):
        raise IncrementalCollectionError("incremental_registry_invalid")

    sources: list[IncrementalSourceSpec] = []
    source_ids: set[str] = set()
    board_ids: set[str] = set()
    source_keys = {
        "sourceId", "boardId", "mode", "completeListSnapshot", "pageSize", "maximumPages",
        "maximumNotices", "maximumSourceHttpRequests", "frontierWindowSize",
    }
    for item in raw_sources:
        if not isinstance(item, Mapping):
            raise IncrementalCollectionError("incremental_registry_invalid")
        _require_keys(item, source_keys, "incremental_registry_invalid")
        source_id, board_id = item.get("sourceId"), item.get("boardId")
        numeric_values = (item.get("pageSize"), item.get("maximumPages"), item.get("maximumNotices"), item.get("maximumSourceHttpRequests"), item.get("frontierWindowSize"))
        if (
            not isinstance(source_id, str)
            or _SOURCE_ID_RE.fullmatch(source_id) is None
            or not isinstance(board_id, str)
            or board_id not in AUTHORIZED_BOARD_IDS
            or item.get("mode") != "incremental"
            or item.get("completeListSnapshot") is not False
            or any(not _positive_int(number) for number in numeric_values)
            or item["frontierWindowSize"] < 3
            or source_id in source_ids
            or board_id in board_ids
        ):
            raise IncrementalCollectionError("incremental_registry_invalid")
        source_ids.add(source_id)
        board_ids.add(board_id)
        sources.append(IncrementalSourceSpec(
            source_id, board_id, "incremental", False, item["pageSize"], item["maximumPages"],
            item["maximumNotices"], item["maximumSourceHttpRequests"], item["frontierWindowSize"],
        ))
    if run_limit < max(item.maximum_source_http_requests for item in sources) or run_limit > sum(item.maximum_source_http_requests for item in sources):
        raise IncrementalCollectionError("incremental_registry_invalid")
    return IncrementalRegistry(INSTITUTION_ID, tuple(sources), run_limit)


def _validate_pst_sns(value: object, *, allow_empty: bool) -> tuple[str, ...]:
    if not isinstance(value, list) or (not value and not allow_empty) or len(set(value)) != len(value):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    if any(not isinstance(item, str) or _PST_SN_RE.fullmatch(item) is None for item in value):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    return tuple(value)


def _validate_hashes(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    if any(not isinstance(key, str) or _PST_SN_RE.fullmatch(key) is None or not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None for key, digest in value.items()):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    return dict(value)


def _validate_batch_id(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or _BATCH_ID_RE.fullmatch(value) is None:
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    return value


def _parse_source_state(
    value: object,
    expected_board_id: str,
    frontier_window_size: int | None,
) -> IncrementalSourceState:
    if not isinstance(value, Mapping):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    keys = {
        "boardId", "bootstrapCompleted", "coverageStartPstSn", "frontierPstSns", "pendingPstSns",
        "sourceNoticeContentHashes", "sourceNoticeObservationHashes", "sourceNoticeMetadataFingerprints",
        "lastCleanBatchId", "lastSuccessfulBatchId", "lastScanCompletedAt", "lastScanPageCount",
    }
    _require_keys(value, keys, "incremental_checkpoint_invalid")
    board_id = value.get("boardId")
    bootstrap = value.get("bootstrapCompleted")
    coverage = value.get("coverageStartPstSn")
    frontier = _validate_pst_sns(value.get("frontierPstSns"), allow_empty=not bootstrap)
    pending = _validate_pst_sns(value.get("pendingPstSns"), allow_empty=True)
    content_hashes = _validate_hashes(value.get("sourceNoticeContentHashes"))
    observation_hashes = _validate_hashes(
        value.get("sourceNoticeObservationHashes")
    )
    metadata_fingerprints = _validate_hashes(
        value.get("sourceNoticeMetadataFingerprints")
    )
    completed_at = value.get("lastScanCompletedAt")
    page_count = value.get("lastScanPageCount")
    if (
        board_id != expected_board_id
        or board_id not in AUTHORIZED_BOARD_IDS
        or not isinstance(bootstrap, bool)
        or not _positive_int(page_count)
        or (coverage is not None and (not isinstance(coverage, str) or _PST_SN_RE.fullmatch(coverage) is None))
        or (completed_at is not None and (not isinstance(completed_at, str) or not _is_aware_iso_timestamp(completed_at)))
    ):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    if bootstrap and (coverage is None or not frontier):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    if not bootstrap and (coverage is not None or frontier):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    if (
        bootstrap
        and frontier_window_size is not None
        and len(frontier) > frontier_window_size
    ):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    if bootstrap:
        successful_pst_sns = {*frontier, coverage}
        if (
            not successful_pst_sns.issubset(content_hashes)
            or not successful_pst_sns.issubset(observation_hashes)
            or not successful_pst_sns.issubset(metadata_fingerprints)
        ):
            raise IncrementalCollectionError("incremental_checkpoint_invalid")
    return IncrementalSourceState(
        board_id, bootstrap, coverage, frontier, pending,
        content_hashes,
        observation_hashes,
        metadata_fingerprints,
        _validate_batch_id(value.get("lastCleanBatchId")),
        _validate_batch_id(value.get("lastSuccessfulBatchId")),
        completed_at, page_count,
    )


def _is_aware_iso_timestamp(value: str) -> bool:
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _expected_source_context(
    source_specs: object,
) -> dict[str, tuple[str, int | None]]:
    if isinstance(source_specs, IncrementalRegistry):
        return {
            item.source_id: (item.board_id, item.frontier_window_size)
            for item in source_specs.sources
        }
    if isinstance(source_specs, Mapping):
        contexts: dict[str, tuple[str, int | None]] = {}
        for source_id, value in source_specs.items():
            if isinstance(value, IncrementalSourceSpec):
                contexts[source_id] = (value.board_id, value.frontier_window_size)
            elif isinstance(value, str):
                contexts[source_id] = (value, None)
            else:
                raise IncrementalCollectionError("incremental_checkpoint_invalid")
        return contexts
    raise IncrementalCollectionError("incremental_checkpoint_invalid")


def load_incremental_checkpoint(value: object, source_specs: object) -> IncrementalCheckpoint:
    """Validate a v2 checkpoint; absent sources remain unbootstrapped by design."""

    raw = _coerce_json(value, code="incremental_checkpoint_invalid")
    expected_sources = _expected_source_context(source_specs)
    if not isinstance(raw, Mapping):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    _require_keys(raw, {"schemaVersion", "institutionId", "sources"}, "incremental_checkpoint_invalid")
    if raw.get("schemaVersion") != CHECKPOINT_V2_SCHEMA or raw.get("institutionId") != INSTITUTION_ID or not isinstance(raw.get("sources"), Mapping):
        raise IncrementalCollectionError("incremental_checkpoint_invalid")
    states: dict[str, IncrementalSourceState] = {}
    for source_id, state in raw["sources"].items():
        if not isinstance(source_id, str) or source_id not in expected_sources:
            raise IncrementalCollectionError("incremental_checkpoint_invalid")
        board_id, frontier_window_size = expected_sources[source_id]
        states[source_id] = _parse_source_state(
            state,
            board_id,
            frontier_window_size,
        )
    return IncrementalCheckpoint(INSTITUTION_ID, states)


def metadata_fingerprint(item: ListItem) -> str:
    """Hash stable list metadata without volatile views or parsed page position."""

    return _canonical_hash({
        "boardId": item.board_id,
        "pstSn": item.pst_sn,
        "title": item.title,
        "campusLabel": item.campus_label,
        "authorLabel": item.author_label,
        "publishedAt": item.published_at,
        "applicationPeriodStart": item.application_period_start,
        "applicationPeriodEnd": item.application_period_end,
        "pinned": item.pinned,
    })


def _notice_value(notice: Mapping[str, object], *names: str) -> object:
    for name in names:
        if name in notice:
            return notice[name]
    return None


def _attachment_identity(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    keys = (
        "id",
        "attachmentId",
        "name",
        "fileName",
        "filename",
        "display_name",
        "server_name",
        "url",
        "href",
        "download_url",
        "path",
        "size",
        "size_bytes",
        "contentHash",
        "sha256",
    )
    return [
        {key: attachment[key] for key in keys if key in attachment}
        for attachment in value
        if isinstance(attachment, Mapping)
    ]


def _list_metadata_identity(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return {}
    keys = (
        "board_id",
        "pst_sn",
        "title",
        "notice_no",
        "campus",
        "author",
        "published_at",
        "application_period_start",
        "application_period_end",
        "is_pinned",
    )
    return {key: value[key] for key in keys if key in value}


def observation_hash(notice: Mapping[str, object]) -> str:
    """Hash stable collection observations without changing normalized notice JSON."""

    if not isinstance(notice, Mapping):
        raise IncrementalCollectionError("observation_hash_invalid")
    return _canonical_hash({
        "pstSn": _notice_value(notice, "pstSn", "pst_sn", "sourceNoticeId"),
        "title": _notice_value(notice, "title"),
        "publishedAt": _notice_value(notice, "publishedAt", "published_at", "publishedDate"),
        "campusLabel": _notice_value(notice, "campusLabel", "campus_label"),
        "authorLabel": _notice_value(notice, "authorLabel", "author_label"),
        "applicationPeriodStart": _notice_value(notice, "applicationPeriodStart", "application_period_start"),
        "applicationPeriodEnd": _notice_value(notice, "applicationPeriodEnd", "application_period_end"),
        "pinned": _notice_value(notice, "pinned"),
        "campusScope": _notice_value(notice, "campusScope"),
        "listMetadata": _list_metadata_identity(_notice_value(notice, "listMetadata")),
        "bodyText": _notice_value(notice, "bodyText", "body_text", "content", "extractedText"),
        "attachments": _attachment_identity(_notice_value(notice, "attachments")),
    })
