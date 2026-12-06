"""Strict contracts for the list-only notice-publication calendar."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import re
from pathlib import Path
from typing import Any, Literal
from unicodedata import category, normalize
from urllib.parse import urlsplit

from noticepilot_published_notice_campus import (
    PublishedNoticeCampusCompanion,
    PublishedNoticeCampusError,
    classify_published_notice_campus,
)
from noticepilot_published_notice_personal_config import (
    load_published_notice_personal_calendar_config,
)


NOTICE_LISTING_SCHEMA = "noticepilot.noticeListing.v0.1"
NOTICE_LISTING_CAMPUS_SCHEMA = "noticepilot.noticeListing.v0.2"
PUBLISHED_ENTRY_SCHEMA = "noticepilot.publishedNoticeCalendarEntry.v0.1"
COLLECTION_CHECKPOINT_SCHEMA = (
    "noticepilot.publishedNoticeCollectionCheckpoint.v0.1"
)
_PACKAGE_ROOT = Path(__file__).resolve().parent
PERSONAL_CALENDAR_CONFIG = load_published_notice_personal_calendar_config(
    _PACKAGE_ROOT / "configs/published_notice_personal_calendar.v0.2.json",
    _PACKAGE_ROOT / "configs/knu_board_registry.v0.2.json",
)
AUTHORIZED_INSTITUTION_ID = PERSONAL_CALENDAR_CONFIG.institution_id
AUTHORIZED_BOARD_ORDER = PERSONAL_CALENDAR_CONFIG.canonical_board_ids
AUTHORIZED_BOARD_IDS = frozenset(AUTHORIZED_BOARD_ORDER)

_UID_DOMAIN = PUBLISHED_ENTRY_SCHEMA
_NOTICE_ID_RE = re.compile(r"[0-9]+")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_INSTITUTION_ID_RE = re.compile(
    r"[a-z0-9]+(?:[.-][a-z0-9]+)+"
)
_ALLOWED_DETAIL_HOSTS = frozenset({"kangwon.ac.kr", "www.kangwon.ac.kr"})
_BUSINESS_NOTICE_BOARD_ID = "biz-community-notice"
_LISTING_KEYS_V1 = frozenset(
    {
        "schemaVersion",
        "institutionId",
        "boardId",
        "noticeId",
        "title",
        "publishedDate",
        "detailUrl",
        "observedAt",
    }
)
_LISTING_KEYS_V2 = _LISTING_KEYS_V1 | {"campusLabel"}


class PublishedNoticeCalendarError(ValueError):
    """Fail-closed contract error that exposes only a stable coarse code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class NoticeListing:
    schema_version: str
    institution_id: str
    board_id: str
    notice_id: str
    title: str
    published_date: str
    detail_url: str
    observed_at: str
    campus: PublishedNoticeCampusCompanion | None = None


@dataclass(frozen=True, slots=True)
class PublishedNoticeCalendarProjection:
    institution_id: str
    board_id: str
    notice_id: str
    uid: str
    summary: str
    start_date: str
    source_url: str
    observed_at: str
    campus: PublishedNoticeCampusCompanion | None = None


@dataclass(frozen=True, slots=True)
class PublishedNoticeCalendarEntry:
    schema_version: str
    institution_id: str
    board_id: str
    notice_id: str
    uid: str
    summary: str
    start_date: str
    source_url: str
    sequence: int
    first_observed_at: str
    last_observed_at: str
    last_changed_at: str
    campus: PublishedNoticeCampusCompanion | None = None


@dataclass(frozen=True, slots=True)
class ListingCollectionCheckpoint:
    schema_version: str
    institution_id: str
    board_id: str
    generation: int
    bootstrap_completed: bool
    frontier_notice_ids: tuple[str, ...]
    last_clean_at: str
    updated_at: str

    def __post_init__(self) -> None:
        _validate_collection_checkpoint(self)


@dataclass(frozen=True, slots=True)
class ListingCheckpointUpdate:
    institution_id: str
    board_id: str
    expected_generation: int | None
    next_frontier_notice_ids: tuple[str, ...]
    bootstrap_completed: bool
    observed_at: str

    def __post_init__(self) -> None:
        _validate_checkpoint_update(self)


@dataclass(frozen=True, slots=True)
class EntryTransition:
    state: Literal["inserted", "updated", "unchanged", "stale", "conflict"]
    entry: PublishedNoticeCalendarEntry


def _fail(code: str) -> None:
    raise PublishedNoticeCalendarError(code)


def _valid_identity(
    institution_id: object,
    board_id: object,
    notice_id: object,
) -> bool:
    return (
        institution_id == AUTHORIZED_INSTITUTION_ID
        and isinstance(board_id, str)
        and board_id in AUTHORIZED_BOARD_IDS
        and isinstance(notice_id, str)
        and _NOTICE_ID_RE.fullmatch(notice_id) is not None
    )


def _valid_uid_identity(
    institution_id: object,
    board_id: object,
    notice_id: object,
) -> bool:
    return (
        isinstance(institution_id, str)
        and len(institution_id) <= 253
        and _INSTITUTION_ID_RE.fullmatch(institution_id) is not None
        and isinstance(board_id, str)
        and board_id in AUTHORIZED_BOARD_IDS
        and isinstance(notice_id, str)
        and _NOTICE_ID_RE.fullmatch(notice_id) is not None
    )


def _normalize_title(value: object) -> str:
    if not isinstance(value, str):
        _fail("listing_invalid")
    collapsed = " ".join(normalize("NFC", value).split())
    if (
        not collapsed
        or len(collapsed) > 500
        or any(category(character) == "Cc" for character in collapsed)
    ):
        _fail("listing_invalid")
    return collapsed


def _normalize_date(value: object) -> str:
    if (
        not isinstance(value, str)
        or _DATE_RE.fullmatch(value) is None
    ):
        _fail("listing_invalid")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        _fail("listing_invalid")
    return parsed.isoformat()


def _normalize_timestamp(value: object, *, code: str) -> str:
    if not isinstance(value, str) or not value:
        _fail(code)
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
        offset = parsed.utcoffset()
    except (TypeError, ValueError):
        _fail(code)
    if parsed.tzinfo is None or offset != timedelta(0):
        _fail(code)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _valid_checkpoint_scope(institution_id: object, board_id: object) -> bool:
    return (
        institution_id == AUTHORIZED_INSTITUTION_ID
        and isinstance(board_id, str)
        and board_id in AUTHORIZED_BOARD_IDS
    )


def _valid_frontier(value: object) -> bool:
    return (
        isinstance(value, tuple)
        and bool(value)
        and len(set(value)) == len(value)
        and all(
            isinstance(notice_id, str)
            and _NOTICE_ID_RE.fullmatch(notice_id) is not None
            for notice_id in value
        )
    )


def _validate_collection_checkpoint(
    checkpoint: ListingCollectionCheckpoint,
) -> None:
    if (
        checkpoint.schema_version != COLLECTION_CHECKPOINT_SCHEMA
        or not _valid_checkpoint_scope(
            checkpoint.institution_id,
            checkpoint.board_id,
        )
        or not isinstance(checkpoint.generation, int)
        or isinstance(checkpoint.generation, bool)
        or checkpoint.generation < 1
        or checkpoint.bootstrap_completed is not True
        or not _valid_frontier(checkpoint.frontier_notice_ids)
    ):
        _fail("checkpoint_invalid")
    last_clean_at = _normalize_timestamp(
        checkpoint.last_clean_at,
        code="checkpoint_invalid",
    )
    updated_at = _normalize_timestamp(
        checkpoint.updated_at,
        code="checkpoint_invalid",
    )
    if (
        last_clean_at != checkpoint.last_clean_at
        or updated_at != checkpoint.updated_at
        or datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        < datetime.fromisoformat(last_clean_at.replace("Z", "+00:00"))
    ):
        _fail("checkpoint_invalid")


def _validate_checkpoint_update(update: ListingCheckpointUpdate) -> None:
    generation = update.expected_generation
    if (
        not _valid_checkpoint_scope(update.institution_id, update.board_id)
        or (
            generation is not None
            and (
                not isinstance(generation, int)
                or isinstance(generation, bool)
                or generation < 1
            )
        )
        or not _valid_frontier(update.next_frontier_notice_ids)
        or update.bootstrap_completed is not True
    ):
        _fail("checkpoint_invalid")
    observed_at = _normalize_timestamp(
        update.observed_at,
        code="checkpoint_invalid",
    )
    if observed_at != update.observed_at:
        _fail("checkpoint_invalid")


def _normalize_detail_url(
    value: object,
    *,
    board_id: str,
    notice_id: str,
    code: str,
) -> str:
    if not isinstance(value, str) or not value:
        _fail(code)
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        _fail(code)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if board_id == _BUSINESS_NOTICE_BOARD_ID:
        expected = (
            "https://biz.kangwon.ac.kr/biz/community/notice.do"
            f"?mode=view&articleNo={notice_id}&article.offset=0&articleLimit=10"
        )
        if (
            parsed.scheme != "https"
            or hostname != "biz.kangwon.ac.kr"
            or parsed.username is not None
            or parsed.password is not None
            or port is not None
            or parsed.fragment
            or value != expected
        ):
            _fail(code)
        return expected
    if (
        parsed.scheme != "https"
        or hostname not in _ALLOWED_DETAIL_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.fragment
    ):
        _fail(code)
    expected = (
        f"https://{hostname}/ko/bbs/{board_id}/detail.do?pstSn={notice_id}"
    )
    if value != expected:
        _fail(code)
    return expected


def validate_notice_listing(payload: Mapping[str, Any]) -> NoticeListing:
    """Validate and normalize one source-facing list observation."""

    if not isinstance(payload, Mapping):
        _fail("listing_invalid")
    schema_version = payload.get("schemaVersion")
    if schema_version == NOTICE_LISTING_SCHEMA:
        if set(payload) != _LISTING_KEYS_V1:
            _fail("listing_invalid")
        campus = None
    elif schema_version == NOTICE_LISTING_CAMPUS_SCHEMA:
        if set(payload) != _LISTING_KEYS_V2:
            _fail("listing_invalid")
        try:
            campus = classify_published_notice_campus(payload["campusLabel"])
        except PublishedNoticeCampusError:
            _fail("listing_invalid")
    else:
        _fail("listing_invalid")
    if not _valid_identity(
        payload["institutionId"],
        payload["boardId"],
        payload["noticeId"],
    ):
        _fail("listing_invalid")

    institution_id = str(payload["institutionId"])
    board_id = str(payload["boardId"])
    notice_id = str(payload["noticeId"])
    return NoticeListing(
        schema_version=str(schema_version),
        institution_id=institution_id,
        board_id=board_id,
        notice_id=notice_id,
        title=_normalize_title(payload["title"]),
        published_date=_normalize_date(payload["publishedDate"]),
        detail_url=_normalize_detail_url(
            payload["detailUrl"],
            board_id=board_id,
            notice_id=notice_id,
            code="listing_invalid",
        ),
        observed_at=_normalize_timestamp(
            payload["observedAt"],
            code="listing_invalid",
        ),
        campus=campus,
    )


def derive_published_notice_uid(
    institution_id: str,
    board_id: str,
    notice_id: str,
) -> str:
    """Derive the v0.1 stable UID from immutable source identity bytes."""

    if not _valid_uid_identity(institution_id, board_id, notice_id):
        _fail("identity_invalid")
    identity_bytes = b"\0".join(
        value.encode("utf-8")
        for value in (_UID_DOMAIN, institution_id, board_id, notice_id)
    )
    return hashlib.sha256(identity_bytes).hexdigest() + "@noticepilot"


def _projection_from_listing(
    listing: NoticeListing,
) -> PublishedNoticeCalendarProjection:
    return PublishedNoticeCalendarProjection(
        institution_id=listing.institution_id,
        board_id=listing.board_id,
        notice_id=listing.notice_id,
        uid=derive_published_notice_uid(
            listing.institution_id,
            listing.board_id,
            listing.notice_id,
        ),
        summary=listing.title,
        start_date=listing.published_date,
        source_url=listing.detail_url,
        observed_at=listing.observed_at,
        campus=listing.campus,
    )


def _revalidate_listing(listing: NoticeListing) -> NoticeListing:
    try:
        payload: dict[str, object] = {
            "schemaVersion": listing.schema_version,
            "institutionId": listing.institution_id,
            "boardId": listing.board_id,
            "noticeId": listing.notice_id,
            "title": listing.title,
            "publishedDate": listing.published_date,
            "detailUrl": listing.detail_url,
            "observedAt": listing.observed_at,
        }
        if listing.schema_version == NOTICE_LISTING_CAMPUS_SCHEMA:
            if listing.campus is None:
                _fail("projection_invalid")
            payload["campusLabel"] = listing.campus.source_label
        return validate_notice_listing(payload)
    except (AttributeError, PublishedNoticeCalendarError):
        _fail("projection_invalid")


def project_notice_listing(
    listing: NoticeListing,
) -> PublishedNoticeCalendarProjection:
    """Map an already validated listing into the persisted projection draft."""

    if not isinstance(listing, NoticeListing):
        _fail("projection_invalid")
    validated = _revalidate_listing(listing)
    if validated != listing:
        _fail("projection_invalid")
    try:
        return _projection_from_listing(validated)
    except PublishedNoticeCalendarError:
        _fail("projection_invalid")


def _validate_projection(
    projection: PublishedNoticeCalendarProjection,
) -> PublishedNoticeCalendarProjection:
    if not isinstance(projection, PublishedNoticeCalendarProjection):
        _fail("transition_invalid")
    listing = NoticeListing(
        schema_version=(
            NOTICE_LISTING_SCHEMA
            if projection.campus is None
            else NOTICE_LISTING_CAMPUS_SCHEMA
        ),
        institution_id=projection.institution_id,
        board_id=projection.board_id,
        notice_id=projection.notice_id,
        title=projection.summary,
        published_date=projection.start_date,
        detail_url=projection.source_url,
        observed_at=projection.observed_at,
        campus=projection.campus,
    )
    try:
        expected = project_notice_listing(listing)
    except PublishedNoticeCalendarError:
        _fail("transition_invalid")
    if expected != projection:
        _fail("transition_invalid")
    return projection


def _validate_entry(
    entry: PublishedNoticeCalendarEntry,
) -> PublishedNoticeCalendarEntry:
    if (
        not isinstance(entry, PublishedNoticeCalendarEntry)
        or entry.schema_version != PUBLISHED_ENTRY_SCHEMA
        or not isinstance(entry.sequence, int)
        or isinstance(entry.sequence, bool)
        or entry.sequence < 0
    ):
        _fail("transition_invalid")
    projection = PublishedNoticeCalendarProjection(
        institution_id=entry.institution_id,
        board_id=entry.board_id,
        notice_id=entry.notice_id,
        uid=entry.uid,
        summary=entry.summary,
        start_date=entry.start_date,
        source_url=entry.source_url,
        observed_at=entry.last_observed_at,
        campus=entry.campus,
    )
    _validate_projection(projection)
    first = _normalize_timestamp(
        entry.first_observed_at,
        code="transition_invalid",
    )
    last = _normalize_timestamp(
        entry.last_observed_at,
        code="transition_invalid",
    )
    changed = _normalize_timestamp(
        entry.last_changed_at,
        code="transition_invalid",
    )
    first_time = datetime.fromisoformat(first.replace("Z", "+00:00"))
    last_time = datetime.fromisoformat(last.replace("Z", "+00:00"))
    changed_time = datetime.fromisoformat(changed.replace("Z", "+00:00"))
    if (
        first != entry.first_observed_at
        or last != entry.last_observed_at
        or changed != entry.last_changed_at
        or not (first_time <= changed_time <= last_time)
        or (entry.sequence == 0 and changed_time != first_time)
        or (entry.sequence > 0 and changed_time <= first_time)
    ):
        _fail("transition_invalid")
    return entry


def _semantic_values(
    value: PublishedNoticeCalendarEntry | PublishedNoticeCalendarProjection,
) -> tuple[str, str, str, PublishedNoticeCampusCompanion | None]:
    if isinstance(value, PublishedNoticeCalendarEntry):
        return value.summary, value.start_date, value.source_url, value.campus
    return value.summary, value.start_date, value.source_url, value.campus


def transition_published_notice_entry(
    current: PublishedNoticeCalendarEntry | None,
    incoming: PublishedNoticeCalendarProjection,
) -> EntryTransition:
    """Apply the v0.1 monotonic revision rules without persistence side effects."""

    incoming = _validate_projection(incoming)
    if current is None:
        observed_at = incoming.observed_at
        return EntryTransition(
            "inserted",
            PublishedNoticeCalendarEntry(
                schema_version=PUBLISHED_ENTRY_SCHEMA,
                institution_id=incoming.institution_id,
                board_id=incoming.board_id,
                notice_id=incoming.notice_id,
                uid=incoming.uid,
                summary=incoming.summary,
                start_date=incoming.start_date,
                source_url=incoming.source_url,
                sequence=0,
                first_observed_at=observed_at,
                last_observed_at=observed_at,
                last_changed_at=observed_at,
                campus=incoming.campus,
            ),
        )

    current = _validate_entry(current)
    if (
        current.institution_id,
        current.board_id,
        current.notice_id,
        current.uid,
    ) != (
        incoming.institution_id,
        incoming.board_id,
        incoming.notice_id,
        incoming.uid,
    ):
        _fail("transition_invalid")

    current_time = datetime.fromisoformat(
        current.last_observed_at.replace("Z", "+00:00")
    )
    incoming_time = datetime.fromisoformat(
        incoming.observed_at.replace("Z", "+00:00")
    )
    same_values = _semantic_values(current) == _semantic_values(incoming)

    if incoming_time < current_time:
        return EntryTransition("stale", current)
    if incoming_time == current_time:
        return EntryTransition("unchanged" if same_values else "conflict", current)
    if same_values:
        return EntryTransition(
            "unchanged",
            replace(current, last_observed_at=incoming.observed_at),
        )
    return EntryTransition(
        "updated",
        replace(
            current,
            summary=incoming.summary,
            start_date=incoming.start_date,
            source_url=incoming.source_url,
            sequence=current.sequence + 1,
            last_observed_at=incoming.observed_at,
            last_changed_at=incoming.observed_at,
            campus=incoming.campus,
        ),
    )
