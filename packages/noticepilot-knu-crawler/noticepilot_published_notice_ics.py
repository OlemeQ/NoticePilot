"""Deterministic RFC 5545 serialization for published-notice entries."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from unicodedata import category

from noticepilot_published_notice_calendar import (
    PERSONAL_CALENDAR_CONFIG,
    PublishedNoticeCalendarEntry,
    PublishedNoticeCalendarError,
    PublishedNoticeCalendarProjection,
    transition_published_notice_entry,
)
from noticepilot_published_notice_deduplication import (
    PublishedNoticeDeduplicationError,
    suppress_published_notice_duplicates,
)
from noticepilot_published_notice_campus import (
    PublishedNoticeCampusError,
    PublishedNoticeCampusPreference,
    format_published_notice_summary,
    published_notice_matches_campus_preference,
)


_PRODID = "-//NoticePilot//Published Notice Calendar v0.1//KO"
_BUSINESS_NOTICE_BOARD_ID = "biz-community-notice"


class PublishedNoticeIcsError(ValueError):
    """Coarse fail-closed error for invalid serializer input."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _fail(code: str) -> None:
    raise PublishedNoticeIcsError(code)


@dataclass(frozen=True, slots=True)
class PublishedNoticeBoardProjectionCount:
    board_id: str
    source_count: int
    campus_excluded_count: int
    deduplicated_count: int
    included_count: int
    excluded_count: int


@dataclass(frozen=True, slots=True)
class PublishedNoticePersonalProjectionResult:
    entries: tuple[PublishedNoticeCalendarEntry, ...]
    source_count: int
    campus_excluded_count: int
    deduplicated_count: int
    included_count: int
    excluded_count: int
    board_counts: tuple[PublishedNoticeBoardProjectionCount, ...]


def _escape_text(value: str) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    safe = "".join(
        character
        for character in normalized
        if character == "\n" or category(character) != "Cc"
    )
    return (
        safe.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _safe_url(value: str) -> str:
    if not isinstance(value, str) or not value:
        _fail("entry_invalid")
    if any(
        character in {"\r", "\n"} or category(character) == "Cc"
        for character in value
    ):
        _fail("entry_invalid")
    return value


def _fold_line(line: str) -> bytes:
    chunks: list[bytes] = []
    current = b""
    for character in line:
        encoded = character.encode("utf-8")
        if current and len(current) + len(encoded) > 75:
            chunks.append(current)
            current = b" " + encoded
        else:
            current += encoded
    chunks.append(current)
    return b"\r\n".join(chunks) + b"\r\n"


def _validated_entry(value: object) -> PublishedNoticeCalendarEntry:
    if not isinstance(value, PublishedNoticeCalendarEntry):
        _fail("entry_invalid")
    incoming = PublishedNoticeCalendarProjection(
        institution_id=value.institution_id,
        board_id=value.board_id,
        notice_id=value.notice_id,
        uid=value.uid,
        summary=value.summary,
        start_date=value.start_date,
        source_url=value.source_url,
        observed_at=value.last_observed_at,
        campus=value.campus,
    )
    try:
        transition = transition_published_notice_entry(value, incoming)
    except PublishedNoticeCalendarError:
        _fail("entry_invalid")
    if transition.state != "unchanged" or transition.entry != value:
        _fail("entry_invalid")
    _safe_url(value.source_url)
    return value


def _utc_basic(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        _fail("entry_invalid")
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        _fail("entry_invalid")
    return parsed.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _date_lines(value: str) -> tuple[str, str]:
    try:
        start = date.fromisoformat(value)
        end = start + timedelta(days=1)
    except (TypeError, ValueError, OverflowError):
        _fail("entry_invalid")
    return (
        f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
        f"DTEND;VALUE=DATE:{end:%Y%m%d}",
    )


def _event_lines(entry: PublishedNoticeCalendarEntry) -> list[str]:
    start_line, end_line = _date_lines(entry.start_date)
    stamp = _utc_basic(entry.last_changed_at)
    lines = [
        "BEGIN:VEVENT",
        f"UID:{entry.uid}",
        f"DTSTAMP:{stamp}",
        f"LAST-MODIFIED:{stamp}",
        f"SEQUENCE:{entry.sequence}",
        start_line,
        end_line,
        f"SUMMARY:{_escape_text(entry.summary)}",
    ]
    lines.extend(
        (
            f"DESCRIPTION:{_escape_text(entry.source_url)}",
            f"URL:{_safe_url(entry.source_url)}",
        )
    )
    lines.append("END:VEVENT")
    return lines


def project_personal_published_notice_feed(
    *,
    entries: Sequence[PublishedNoticeCalendarEntry],
    preference: PublishedNoticeCampusPreference,
) -> PublishedNoticePersonalProjectionResult:
    """Filter, suppress, decorate, and count one personal campus projection."""

    if (
        isinstance(entries, (str, bytes))
        or not isinstance(entries, Sequence)
        or not isinstance(preference, PublishedNoticeCampusPreference)
    ):
        _fail("entries_invalid")
    campus_included: list[PublishedNoticeCalendarEntry] = []
    identities: set[tuple[str, str, str]] = set()
    uids: set[str] = set()
    source_counts = {
        board_id: 0 for board_id in PERSONAL_CALENDAR_CONFIG.canonical_board_ids
    }
    campus_excluded_counts = {board_id: 0 for board_id in source_counts}
    for value in entries:
        entry = _validated_entry(value)
        identity = (entry.institution_id, entry.board_id, entry.notice_id)
        if identity in identities or entry.uid in uids:
            _fail("entries_duplicate")
        identities.add(identity)
        uids.add(entry.uid)
        if entry.board_id not in source_counts:
            _fail("entry_invalid")
        source_counts[entry.board_id] += 1
        if entry.campus is None:
            _fail("entry_invalid")
        try:
            included = published_notice_matches_campus_preference(
                entry.campus,
                selected_campuses=preference.selected_campuses,
                include_all=preference.include_all,
                include_unknown=preference.include_unknown,
            )
        except PublishedNoticeCampusError:
            _fail("entry_invalid")
        if included:
            campus_included.append(entry)
        else:
            campus_excluded_counts[entry.board_id] += 1

    try:
        deduplicated = suppress_published_notice_duplicates(campus_included)
    except PublishedNoticeDeduplicationError:
        _fail("entries_invalid")
    suppressed = set(deduplicated.suppressed_identities)
    deduplicated_counts = {board_id: 0 for board_id in source_counts}
    for _institution_id, board_id, _notice_id in suppressed:
        deduplicated_counts[board_id] += 1

    projected: list[PublishedNoticeCalendarEntry] = []
    included_counts = {board_id: 0 for board_id in source_counts}
    for entry in deduplicated.entries:
        if entry.board_id == _BUSINESS_NOTICE_BOARD_ID:
            display_summary = entry.summary
        else:
            try:
                display_summary = format_published_notice_summary(
                    entry.summary,
                    entry.campus,
                )
            except PublishedNoticeCampusError:
                _fail("entry_invalid")
        projected.append(replace(entry, summary=display_summary))
        included_counts[entry.board_id] += 1

    board_counts = tuple(
        PublishedNoticeBoardProjectionCount(
            board_id=board_id,
            source_count=source_counts[board_id],
            campus_excluded_count=campus_excluded_counts[board_id],
            deduplicated_count=deduplicated_counts[board_id],
            included_count=included_counts[board_id],
            excluded_count=(
                campus_excluded_counts[board_id]
                + deduplicated_counts[board_id]
            ),
        )
        for board_id in PERSONAL_CALENDAR_CONFIG.canonical_board_ids
    )
    source_count = sum(source_counts.values())
    campus_excluded_count = sum(campus_excluded_counts.values())
    deduplicated_count = len(suppressed)
    included_count = len(projected)
    excluded_count = campus_excluded_count + deduplicated_count
    if source_count != included_count + excluded_count:
        _fail("entries_invalid")
    return PublishedNoticePersonalProjectionResult(
        entries=tuple(projected),
        source_count=source_count,
        campus_excluded_count=campus_excluded_count,
        deduplicated_count=deduplicated_count,
        included_count=included_count,
        excluded_count=excluded_count,
        board_counts=board_counts,
    )


def project_personal_published_notice_entries(
    *,
    entries: Sequence[PublishedNoticeCalendarEntry],
    preference: PublishedNoticeCampusPreference,
) -> tuple[PublishedNoticeCalendarEntry, ...]:
    """Return the compatible entry tuple from the strict personal projection."""

    return project_personal_published_notice_feed(
        entries=entries,
        preference=preference,
    ).entries


def _serialize_validated_entries(
    *,
    calendar_name: str,
    entries: Sequence[PublishedNoticeCalendarEntry],
) -> bytes:
    if not isinstance(calendar_name, str):
        _fail("calendar_invalid")
    ordered = sorted(
        entries,
        key=lambda item: (
            item.start_date,
            item.uid,
            item.institution_id,
            item.board_id,
            item.notice_id,
        ),
    )
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{_PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape_text(calendar_name)}",
    ]
    for entry in ordered:
        lines.extend(_event_lines(entry))
    lines.append("END:VCALENDAR")
    return b"".join(_fold_line(line) for line in lines)


def serialize_personal_published_notice_calendar_ics(
    *,
    calendar_name: str,
    entries: Sequence[PublishedNoticeCalendarEntry],
    preference: PublishedNoticeCampusPreference,
) -> bytes:
    """Render the strict personal campus projection without mutating entries."""

    projected = project_personal_published_notice_feed(
        entries=entries,
        preference=preference,
    ).entries
    return _serialize_validated_entries(
        calendar_name=calendar_name,
        entries=projected,
    )


def serialize_published_notice_calendar_ics(
    *,
    calendar_name: str,
    entries: Sequence[PublishedNoticeCalendarEntry],
) -> bytes:
    """Render validated persisted entries without clock or network dependencies."""

    if not isinstance(calendar_name, str):
        _fail("calendar_invalid")
    if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
        _fail("entries_invalid")

    validated: list[PublishedNoticeCalendarEntry] = []
    identities: set[tuple[str, str, str]] = set()
    uids: set[str] = set()
    for value in entries:
        entry = _validated_entry(value)
        identity = (
            entry.institution_id,
            entry.board_id,
            entry.notice_id,
        )
        if identity in identities or entry.uid in uids:
            _fail("entries_duplicate")
        identities.add(identity)
        uids.add(entry.uid)
        validated.append(entry)

    return _serialize_validated_entries(
        calendar_name=calendar_name,
        entries=validated,
    )


__all__ = [
    "PublishedNoticeBoardProjectionCount",
    "PublishedNoticeIcsError",
    "PublishedNoticePersonalProjectionResult",
    "project_personal_published_notice_entries",
    "project_personal_published_notice_feed",
    "serialize_personal_published_notice_calendar_ics",
    "serialize_published_notice_calendar_ics",
]
