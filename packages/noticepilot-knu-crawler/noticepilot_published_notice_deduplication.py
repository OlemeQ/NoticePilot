"""Deterministic metadata-only suppression for personal published notices."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from unicodedata import category, normalize

from noticepilot_published_notice_calendar import (
    PERSONAL_CALENDAR_CONFIG,
    PublishedNoticeCalendarEntry,
)


_BUSINESS_NOTICE_BOARD_ID = "biz-community-notice"


class PublishedNoticeDeduplicationError(ValueError):
    """Stable fail-closed error for invalid deduplication inputs."""

    def __init__(self, code: str = "deduplication_invalid") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class PublishedNoticeDeduplicationResult:
    entries: tuple[PublishedNoticeCalendarEntry, ...]
    suppressed_identities: tuple[tuple[str, str, str], ...]


def _fail() -> None:
    raise PublishedNoticeDeduplicationError()


def normalize_published_notice_dedupe_title(value: object) -> str:
    """Apply only NFC, whitespace collapse, and one reviewed source label."""

    if not isinstance(value, str) or any(
        category(character) == "Cc" and not character.isspace()
        for character in value
    ):
        _fail()
    normalized = " ".join(normalize("NFC", value).split())
    for label in PERSONAL_CALENDAR_CONFIG.leading_source_labels:
        if normalized.startswith(label):
            normalized = " ".join(normalized[len(label) :].split())
            break
    return normalized


def _identity(entry: PublishedNoticeCalendarEntry) -> tuple[str, str, str]:
    return entry.institution_id, entry.board_id, entry.notice_id


def _sort_key(entry: PublishedNoticeCalendarEntry) -> tuple[int, int, str]:
    try:
        ordinal = PERSONAL_CALENDAR_CONFIG.canonical_board_ordinal[entry.board_id]
        if not entry.notice_id.isascii() or not entry.notice_id.isdecimal():
            raise ValueError
        notice_number = int(entry.notice_id)
    except (AttributeError, KeyError, TypeError, ValueError):
        _fail()
    return ordinal, notice_number, entry.uid


def _candidate_key(entry: PublishedNoticeCalendarEntry) -> tuple[object, ...]:
    campus = entry.campus
    if campus is None:
        _fail()
    return (
        entry.start_date,
        campus.schema_version,
        campus.scope,
        campus.campuses,
        campus.source_label,
        normalize_published_notice_dedupe_title(entry.summary),
    )


def suppress_published_notice_duplicates(
    entries: Sequence[PublishedNoticeCalendarEntry],
) -> PublishedNoticeDeduplicationResult:
    """Suppress only lower-priority rows named by the canonical precedence."""

    if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
        _fail()
    validated: list[PublishedNoticeCalendarEntry] = []
    identities: set[tuple[str, str, str]] = set()
    uids: set[str] = set()
    keys: dict[tuple[str, str, str], tuple[object, ...]] = {}
    identity_sort_keys: dict[tuple[str, str, str], tuple[int, int, str]] = {}
    available: set[tuple[str, tuple[object, ...]]] = set()
    for value in entries:
        if not isinstance(value, PublishedNoticeCalendarEntry):
            _fail()
        sort_key = _sort_key(value)
        identity = _identity(value)
        if identity in identities or value.uid in uids:
            _fail()
        identities.add(identity)
        uids.add(value.uid)
        key = _candidate_key(value)
        keys[identity] = key
        identity_sort_keys[identity] = sort_key
        available.add((value.board_id, key))
        validated.append(value)

    preferred_by_suppressed: dict[str, set[str]] = {}
    for preferred, suppressed in PERSONAL_CALENDAR_CONFIG.deduplication_precedence:
        preferred_by_suppressed.setdefault(suppressed, set()).add(preferred)
    exact_non_business_titles = {
        entry.summary
        for entry in validated
        if entry.board_id != _BUSINESS_NOTICE_BOARD_ID
    }

    included: list[PublishedNoticeCalendarEntry] = []
    suppressed_identities: list[tuple[str, str, str]] = []
    for entry in validated:
        identity = _identity(entry)
        key = keys[identity]
        preferred_boards = preferred_by_suppressed.get(entry.board_id, set())
        if (
            entry.board_id == _BUSINESS_NOTICE_BOARD_ID
            and entry.summary in exact_non_business_titles
        ) or any((preferred, key) in available for preferred in preferred_boards):
            suppressed_identities.append(identity)
        else:
            included.append(entry)

    return PublishedNoticeDeduplicationResult(
        entries=tuple(sorted(included, key=_sort_key)),
        suppressed_identities=tuple(
            sorted(
                suppressed_identities,
                key=lambda identity: identity_sort_keys[identity],
            )
        ),
    )


__all__ = [
    "PublishedNoticeDeduplicationError",
    "PublishedNoticeDeduplicationResult",
    "normalize_published_notice_dedupe_title",
    "suppress_published_notice_duplicates",
]
