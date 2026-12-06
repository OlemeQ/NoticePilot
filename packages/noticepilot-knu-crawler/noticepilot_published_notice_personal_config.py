"""Strict shared configuration for the personal published-notice calendar."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any
from unicodedata import category, normalize


CONFIG_SCHEMA_VERSION = "noticepilot.publishedNoticePersonalCalendarConfig.v0.2"
_MAX_CONFIG_BYTES = 64 * 1024
_MAX_SAFE_INTEGER = (1 << 53) - 1
_BOARD_ID_RE = re.compile(r"(?:[0-9]+|biz-community-notice)")


class PublishedNoticePersonalCalendarConfigError(ValueError):
    """Stable fail-closed error for invalid personal calendar configuration."""

    def __init__(self, code: str = "config_invalid") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class PublishedNoticeBoardConfig:
    board_id: str
    display_label: str


@dataclass(frozen=True, slots=True)
class PublishedNoticeCollectionModeConfig:
    maximum_pages: int
    maximum_run_physical_requests: int
    deadline_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class PublishedNoticeCollectionConfig:
    page_size: int
    frontier_window_size: int
    maximum_unique_notices: int
    maximum_pinned_notices: int
    maximum_physical_requests_per_board: int
    connect_timeout_seconds: int
    read_timeout_seconds: int
    refresh: PublishedNoticeCollectionModeConfig


@dataclass(frozen=True, slots=True)
class PublishedNoticePersonalCalendarConfig:
    schema_version: str
    institution_id: str
    calendar_name: str
    timezone: str
    boards: tuple[PublishedNoticeBoardConfig, ...]
    board_source_categories: Mapping[str, str]
    canonical_board_ids: tuple[str, ...]
    canonical_board_ordinal: Mapping[str, int]
    refresh_board_ids: tuple[str, ...]
    excluded_canonical_board_ids: tuple[str, ...]
    rejected_alias_board_ids: tuple[str, ...]
    selected_campuses: tuple[str, ...]
    include_all: bool
    include_unknown: bool
    leading_source_labels: tuple[str, ...]
    deduplication_precedence: tuple[tuple[str, str], ...]
    collection: PublishedNoticeCollectionConfig
    canonical_sha256: str
    _canonical_bytes: bytes


def _fail() -> None:
    raise PublishedNoticePersonalCalendarConfigError()


def _exact_keys(value: object, expected: set[str]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != expected:
        _fail()
    return value


def _valid_string(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or normalize("NFC", value) != value
        or any(category(character) == "Cc" for character in value)
    ):
        _fail()
    return value


def _board_id(value: object) -> str:
    text = _valid_string(value)
    if _BOARD_ID_RE.fullmatch(text) is None:
        _fail()
    return text


def _positive_int(value: object) -> int:
    if type(value) is not int or value <= 0 or value > _MAX_SAFE_INTEGER:
        _fail()
    return value


def _unique_strings(value: object, *, board_ids: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        _fail()
    validator = _board_id if board_ids else _valid_string
    values = tuple(validator(item) for item in value)
    if len(set(values)) != len(values):
        _fail()
    return values


def _read_json(path_value: object) -> object:
    try:
        path = Path(path_value)
        item = path.lstat()
        if stat.S_ISLNK(item.st_mode) or not stat.S_ISREG(item.st_mode):
            _fail()
        raw = path.read_bytes()
        if not raw or len(raw) > _MAX_CONFIG_BYTES:
            _fail()
        return json.loads(raw.decode("utf-8"))
    except PublishedNoticePersonalCalendarConfigError:
        raise
    except (OSError, TypeError, UnicodeError, ValueError):
        _fail()


def _registry_boards(value: object) -> dict[str, Mapping[str, Any]]:
    if not isinstance(value, list) or not value:
        _fail()
    result: dict[str, Mapping[str, Any]] = {}
    for item in value:
        if not isinstance(item, Mapping):
            _fail()
        board_id = _board_id(item.get("boardId"))
        if board_id in result:
            _fail()
        if not isinstance(item.get("canonical"), bool):
            _fail()
        aliases = item.get("aliasBoardIds")
        if not isinstance(aliases, list):
            _fail()
        alias_values = tuple(_board_id(alias) for alias in aliases)
        if len(alias_values) != len(set(alias_values)):
            _fail()
        result[board_id] = item
    return result


def _has_cycle(edges: tuple[tuple[str, str], ...]) -> bool:
    graph: dict[str, set[str]] = {}
    for preferred, suppressed in edges:
        graph.setdefault(preferred, set()).add(suppressed)
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        if any(visit(neighbor) for neighbor in graph.get(node, ())):
            return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(visit(node) for node in graph)


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def load_published_notice_personal_calendar_config(
    config_path: Path,
    board_registry_path: Path,
) -> PublishedNoticePersonalCalendarConfig:
    """Load the shared product policy without fallback board constants."""

    raw = _exact_keys(
        _read_json(config_path),
        {
            "schemaVersion",
            "institutionId",
            "profile",
            "boards",
            "excludedCanonicalBoardIds",
            "rejectedAliasBoardIds",
            "campusPolicy",
            "deduplication",
            "collection",
        },
    )
    if raw["schemaVersion"] != CONFIG_SCHEMA_VERSION:
        _fail()
    institution_id = _valid_string(raw["institutionId"])

    profile = _exact_keys(raw["profile"], {"calendarName", "timezone"})
    calendar_name = _valid_string(profile["calendarName"])
    timezone = _valid_string(profile["timezone"])

    raw_boards = raw["boards"]
    if not isinstance(raw_boards, list) or not raw_boards:
        _fail()
    boards: list[PublishedNoticeBoardConfig] = []
    for value in raw_boards:
        item = _exact_keys(value, {"boardId", "displayLabel"})
        boards.append(
            PublishedNoticeBoardConfig(
                _board_id(item["boardId"]),
                _valid_string(item["displayLabel"]),
            )
        )
    canonical_board_ids = tuple(item.board_id for item in boards)
    if len(set(canonical_board_ids)) != len(canonical_board_ids):
        _fail()

    excluded = _unique_strings(raw["excludedCanonicalBoardIds"], board_ids=True)
    rejected_aliases = _unique_strings(raw["rejectedAliasBoardIds"], board_ids=True)
    configured = set(canonical_board_ids)
    if (
        configured & set(excluded)
        or configured & set(rejected_aliases)
        or set(excluded) & set(rejected_aliases)
    ):
        _fail()

    registry = _registry_boards(_read_json(board_registry_path))
    if any(
        board_id not in registry or registry[board_id].get("canonical") is not True
        for board_id in canonical_board_ids
    ):
        _fail()
    if any(
        board_id not in registry or registry[board_id].get("canonical") is not True
        for board_id in excluded
    ):
        _fail()
    configured_aliases = {
        str(alias)
        for board_id in canonical_board_ids
        for alias in registry[board_id].get("aliasBoardIds", [])
    }
    if any(alias not in configured_aliases for alias in rejected_aliases):
        _fail()
    board_source_categories = MappingProxyType(
        {
            board_id: _valid_string(registry[board_id].get("category"))
            for board_id in canonical_board_ids
        }
    )

    campus = _exact_keys(
        raw["campusPolicy"],
        {"selectedCampuses", "includeAll", "includeUnknown"},
    )
    selected_campuses = _unique_strings(campus["selectedCampuses"])
    if type(campus["includeAll"]) is not bool or type(campus["includeUnknown"]) is not bool:
        _fail()

    deduplication = _exact_keys(
        raw["deduplication"],
        {"leadingSourceLabels", "precedence"},
    )
    leading_labels = _unique_strings(deduplication["leadingSourceLabels"])
    raw_edges = deduplication["precedence"]
    if not isinstance(raw_edges, list) or not raw_edges:
        _fail()
    edges: list[tuple[str, str]] = []
    for value in raw_edges:
        item = _exact_keys(value, {"preferredBoardId", "suppressedBoardId"})
        edge = (_board_id(item["preferredBoardId"]), _board_id(item["suppressedBoardId"]))
        if edge[0] == edge[1] or edge[0] not in configured or edge[1] not in configured:
            _fail()
        edges.append(edge)
    edge_tuple = tuple(edges)
    if len(set(edge_tuple)) != len(edge_tuple) or _has_cycle(edge_tuple):
        _fail()

    collection = _exact_keys(
        raw["collection"],
        {
            "pageSize",
            "frontierWindowSize",
            "maximumUniqueNotices",
            "maximumPinnedNotices",
            "maximumPhysicalRequestsPerBoard",
            "connectTimeoutSeconds",
            "readTimeoutSeconds",
            "refresh",
        },
    )
    page_size = _positive_int(collection["pageSize"])
    frontier_window_size = _positive_int(collection["frontierWindowSize"])
    maximum_unique_notices = _positive_int(collection["maximumUniqueNotices"])
    maximum_pinned_notices = _positive_int(collection["maximumPinnedNotices"])
    maximum_physical_requests = _positive_int(
        collection["maximumPhysicalRequestsPerBoard"]
    )
    connect_timeout = _positive_int(collection["connectTimeoutSeconds"])
    read_timeout = _positive_int(collection["readTimeoutSeconds"])
    refresh = _exact_keys(
        collection["refresh"],
        {"maximumPages", "maximumRunPhysicalRequests", "deadlineSeconds"},
    )
    refresh_pages = _positive_int(refresh["maximumPages"])
    refresh_run_limit = _positive_int(refresh["maximumRunPhysicalRequests"])
    deadline_seconds = _positive_int(refresh["deadlineSeconds"])
    if len(canonical_board_ids) * maximum_physical_requests != refresh_run_limit:
        _fail()

    encoded = _canonical_bytes(raw)
    return PublishedNoticePersonalCalendarConfig(
        schema_version=CONFIG_SCHEMA_VERSION,
        institution_id=institution_id,
        calendar_name=calendar_name,
        timezone=timezone,
        boards=tuple(boards),
        board_source_categories=board_source_categories,
        canonical_board_ids=canonical_board_ids,
        canonical_board_ordinal=MappingProxyType(
            {board_id: index for index, board_id in enumerate(canonical_board_ids)}
        ),
        refresh_board_ids=canonical_board_ids,
        excluded_canonical_board_ids=excluded,
        rejected_alias_board_ids=rejected_aliases,
        selected_campuses=selected_campuses,
        include_all=campus["includeAll"],
        include_unknown=campus["includeUnknown"],
        leading_source_labels=leading_labels,
        deduplication_precedence=edge_tuple,
        collection=PublishedNoticeCollectionConfig(
            page_size=page_size,
            frontier_window_size=frontier_window_size,
            maximum_unique_notices=maximum_unique_notices,
            maximum_pinned_notices=maximum_pinned_notices,
            maximum_physical_requests_per_board=maximum_physical_requests,
            connect_timeout_seconds=connect_timeout,
            read_timeout_seconds=read_timeout,
            refresh=PublishedNoticeCollectionModeConfig(
                maximum_pages=refresh_pages,
                maximum_run_physical_requests=refresh_run_limit,
                deadline_seconds=deadline_seconds,
            ),
        ),
        canonical_sha256=hashlib.sha256(encoded).hexdigest(),
        _canonical_bytes=encoded,
    )


def canonical_config_bytes(config: PublishedNoticePersonalCalendarConfig) -> bytes:
    """Return immutable canonical UTF-8 bytes for parity and plan binding."""

    if not isinstance(config, PublishedNoticePersonalCalendarConfig):
        _fail()
    return config._canonical_bytes


def canonical_published_notice_board_ids(
    value: object,
    config: PublishedNoticePersonalCalendarConfig,
) -> tuple[str, ...]:
    """Validate a non-empty, canonical-order subset of configured boards."""

    if (
        not isinstance(config, PublishedNoticePersonalCalendarConfig)
        or not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or not value
        or any(not isinstance(board_id, str) for board_id in value)
    ):
        _fail()
    candidate = tuple(value)
    if len(set(candidate)) != len(candidate):
        _fail()
    selected = set(candidate)
    canonical = tuple(
        board_id for board_id in config.canonical_board_ids if board_id in selected
    )
    if candidate != canonical:
        _fail()
    return candidate


__all__ = [
    "CONFIG_SCHEMA_VERSION",
    "PublishedNoticeBoardConfig",
    "PublishedNoticeCollectionConfig",
    "PublishedNoticeCollectionModeConfig",
    "PublishedNoticePersonalCalendarConfig",
    "PublishedNoticePersonalCalendarConfigError",
    "canonical_published_notice_board_ids",
    "canonical_config_bytes",
    "load_published_notice_personal_calendar_config",
]
