"""PostgreSQL lifecycle for the list-only published-notice subscription."""
from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from noticepilot_published_notice_personal_config import (
    PublishedNoticePersonalCalendarConfigError,
    canonical_published_notice_board_ids,
    load_published_notice_personal_calendar_config,
)


PROFILE_SCHEMA_VERSION = "noticepilot.publishedNoticeSubscriptionProfile.v0.1"
PROFILE_ID_RE = re.compile(r"^subprof_[0-9a-f]{32}$")
FEED_ID_RE = re.compile(r"^feed_[0-9a-f]{32}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,256}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_ROOT = Path(__file__).resolve().parent
PERSONAL_CALENDAR_CONFIG = load_published_notice_personal_calendar_config(
    _PACKAGE_ROOT / "configs/published_notice_personal_calendar.v0.2.json",
    _PACKAGE_ROOT / "configs/knu_board_registry.v0.2.json",
)
BOARD_ORDER = PERSONAL_CALENDAR_CONFIG.canonical_board_ids
PROFILE_KEYS = {
    "schemaVersion",
    "profileId",
    "profileRevision",
    "institutionId",
    "calendarName",
    "timezone",
    "status",
    "selection",
    "createdAt",
    "updatedAt",
}


class PublishedNoticeSubscriptionValidationError(ValueError):
    pass


class PublishedNoticeSubscriptionConflictError(RuntimeError):
    pass


class PublishedNoticeSubscriptionNotFoundError(RuntimeError):
    pass


class PublishedNoticeSubscriptionIntegrityError(RuntimeError):
    pass


class PublishedNoticeSubscriptionUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class PublishedNoticeSubscriptionProvision:
    profile_id: str
    profile_revision: int
    feed_id: str
    calendar_name: str
    board_ids: tuple[str, ...]
    status: str
    token_fingerprint: str
    subscription_path: str
    issued_at: str
    persists_across_restart: bool = True


@dataclass(frozen=True)
class PublishedNoticeSubscriptionStatus:
    profile_id: str
    profile_revision: int
    feed_id: str
    calendar_name: str
    board_ids: tuple[str, ...]
    status: str
    token_fingerprint: str
    created_at: str
    updated_at: str
    token_rotated_at: str
    persists_across_restart: bool = True


@dataclass(frozen=True)
class ResolvedPublishedNoticeSubscription:
    profile_id: str
    profile_revision: int
    feed_id: str
    calendar_name: str
    board_ids: tuple[str, ...]
    status: str


@dataclass(frozen=True)
class _PersistedSubscription:
    profile: dict[str, object]
    profile_fingerprint: str
    feed_id: str
    feed_status: str
    token_hash: str
    registration_created_at: str
    feed_created_at: str
    feed_updated_at: str
    token_rotated_at: str

    @property
    def profile_id(self) -> str:
        return str(self.profile["profileId"])

    @property
    def profile_revision(self) -> int:
        return int(self.profile["profileRevision"])

    @property
    def calendar_name(self) -> str:
        return str(self.profile["calendarName"])

    @property
    def board_ids(self) -> tuple[str, ...]:
        selection = self.profile["selection"]
        assert isinstance(selection, Mapping)
        values = selection["boardIds"]
        assert isinstance(values, list)
        return tuple(str(value) for value in values)


def canonical_profile_bytes(value: Mapping[str, object]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _profile_fingerprint(value: Mapping[str, object]) -> str:
    return sha256(canonical_profile_bytes(value)).hexdigest()


def _calendar_name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 120
        or value != value.strip()
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise PublishedNoticeSubscriptionValidationError("invalid calendar name")
    return value


def _board_ids(values: object) -> tuple[str, ...]:
    try:
        return canonical_published_notice_board_ids(
            values,
            PERSONAL_CALENDAR_CONFIG,
        )
    except PublishedNoticePersonalCalendarConfigError:
        raise PublishedNoticeSubscriptionValidationError("invalid board selection")


def validate_published_notice_board_ids(values: object) -> tuple[str, ...]:
    """Validate the subscription board selection at bridge/service boundaries."""

    return _board_ids(values)


def _profile_id(value: object) -> str:
    if not isinstance(value, str) or not PROFILE_ID_RE.fullmatch(value):
        raise PublishedNoticeSubscriptionValidationError("invalid profile id")
    return value


def _feed_id(value: object) -> str:
    if not isinstance(value, str) or not FEED_ID_RE.fullmatch(value):
        raise PublishedNoticeSubscriptionValidationError("invalid feed id")
    return value


def _token(value: object) -> str:
    if not isinstance(value, str) or not TOKEN_RE.fullmatch(value):
        raise PublishedNoticeSubscriptionValidationError("invalid capability token")
    return value


def _normalized_timestamp(value: object) -> tuple[str, datetime]:
    if not isinstance(value, str):
        raise PublishedNoticeSubscriptionValidationError("invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PublishedNoticeSubscriptionValidationError("invalid timestamp") from exc
    if parsed.tzinfo is None:
        raise PublishedNoticeSubscriptionValidationError("invalid timestamp")
    utc = parsed.astimezone(timezone.utc)
    return utc.isoformat().replace("+00:00", "Z"), utc


def _timestamp(clock: Callable[[], str] | None) -> tuple[str, datetime]:
    value = clock() if clock is not None else datetime.now(timezone.utc).isoformat()
    return _normalized_timestamp(value)


def _database_timestamp(value: object) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise PublishedNoticeSubscriptionIntegrityError(
                "published-notice subscription integrity failed"
            )
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    try:
        return _normalized_timestamp(value)[0]
    except PublishedNoticeSubscriptionValidationError:
        raise PublishedNoticeSubscriptionIntegrityError(
            "published-notice subscription integrity failed"
        ) from None


def _generated_id(
    factory: Callable[[], str] | None,
    *,
    prefix: str,
    validator: Callable[[object], str],
) -> str:
    value = factory() if factory is not None else f"{prefix}_{secrets.token_hex(16)}"
    return validator(value)


def _generated_token(factory: Callable[[], str] | None) -> str:
    return _token(factory() if factory is not None else secrets.token_urlsafe(32))


def _profile_payload(
    *,
    profile_id: str,
    profile_revision: int,
    calendar_name: str,
    board_ids: tuple[str, ...],
    created_at: str,
    updated_at: str,
) -> dict[str, object]:
    return {
        "schemaVersion": PROFILE_SCHEMA_VERSION,
        "profileId": profile_id,
        "profileRevision": profile_revision,
        "institutionId": "kangwon",
        "calendarName": calendar_name,
        "timezone": "Asia/Seoul",
        "status": "active",
        "selection": {"boardIds": list(board_ids)},
        "createdAt": created_at,
        "updatedAt": updated_at,
    }


def _validate_profile_payload(value: object) -> tuple[dict[str, object], str]:
    if not isinstance(value, Mapping) or set(value) != PROFILE_KEYS:
        raise PublishedNoticeSubscriptionIntegrityError(
            "published-notice subscription integrity failed"
        )
    profile = dict(value)
    try:
        if profile["schemaVersion"] != PROFILE_SCHEMA_VERSION:
            raise ValueError
        _profile_id(profile["profileId"])
        revision = profile["profileRevision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError
        if profile["institutionId"] != "kangwon":
            raise ValueError
        _calendar_name(profile["calendarName"])
        if profile["timezone"] != "Asia/Seoul" or profile["status"] != "active":
            raise ValueError
        selection = profile["selection"]
        if not isinstance(selection, Mapping) or set(selection) != {"boardIds"}:
            raise ValueError
        selected = selection["boardIds"]
        normalized = _board_ids(selected)
        if not isinstance(selected, list) or tuple(selected) != normalized:
            raise ValueError
        created_at, created = _normalized_timestamp(profile["createdAt"])
        updated_at, updated = _normalized_timestamp(profile["updatedAt"])
        if created_at != profile["createdAt"] or updated_at != profile["updatedAt"]:
            raise ValueError
        if updated < created:
            raise ValueError
    except (KeyError, TypeError, ValueError, PublishedNoticeSubscriptionValidationError):
        raise PublishedNoticeSubscriptionIntegrityError(
            "published-notice subscription integrity failed"
        ) from None
    return profile, _profile_fingerprint(profile)


def _connect(database_url: str) -> Any:
    import psycopg

    return psycopg.connect(database_url, connect_timeout=5)


def _safe_close(connection: object | None) -> None:
    if connection is None:
        return
    try:
        connection.close()
    except Exception:
        pass


def _write_settings(cursor: object) -> None:
    cursor.execute("SET LOCAL statement_timeout = '10s'")
    cursor.execute("SET LOCAL lock_timeout = '3s'")
    cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
    cursor.execute("SET LOCAL TIME ZONE 'UTC'")


_SELECT_SUBSCRIPTION = """
SELECT r.profile_id,
       r.feed_id,
       r.created_at,
       f.profile_id,
       f.calendar_name,
       f.status,
       f.token_hash_sha256,
       f.token_prefix,
       f.token_rotated_at,
       f.current_snapshot_id,
       f.etag,
       f.created_at,
       f.updated_at,
       h.current_revision,
       h.status,
       p.institution_id,
       p.status,
       p.profile_fingerprint_sha256,
       p.payload,
       p.created_at,
       p.updated_at
FROM noticepilot.published_notice_feed_registration AS r
JOIN noticepilot.subscription_feed AS f
  ON f.feed_id = r.feed_id
 AND f.profile_id = r.profile_id
JOIN noticepilot.subscription_profile_head AS h
  ON h.profile_id = r.profile_id
JOIN noticepilot.subscription_profile_revision AS p
  ON p.profile_id = h.profile_id
 AND p.profile_revision = h.current_revision
"""


def _select_by_profile(cursor: object, profile_id: str, *, for_update: bool) -> object:
    suffix = " FOR UPDATE OF f, h" if for_update else ""
    cursor.execute(
        _SELECT_SUBSCRIPTION + " WHERE r.profile_id = %s" + suffix,
        (profile_id,),
    )
    return cursor.fetchone()


def _select_by_token_hash(cursor: object, token_hash: str) -> object:
    cursor.execute(
        _SELECT_SUBSCRIPTION + " WHERE f.token_hash_sha256 = %s",
        (token_hash,),
    )
    return cursor.fetchone()


def _persisted(row: object) -> _PersistedSubscription:
    if not isinstance(row, Sequence) or len(row) != 21:
        raise PublishedNoticeSubscriptionIntegrityError(
            "published-notice subscription integrity failed"
        )
    try:
        profile, fingerprint = _validate_profile_payload(row[18])
        token_hash = str(row[6])
        if (
            row[0] != profile["profileId"]
            or row[1] is None
            or row[3] != profile["profileId"]
            or row[4] != profile["calendarName"]
            or row[5] not in {"active", "revoked"}
            or not SHA256_RE.fullmatch(token_hash)
            or row[7] is not None
            or row[9] is not None
            or row[10] is not None
            or row[13] != profile["profileRevision"]
            or row[14] != "active"
            or row[15] != "kangwon"
            or row[16] != "active"
            or row[17] != fingerprint
        ):
            raise ValueError
        registration_created_at = _database_timestamp(row[2])
        token_rotated_at = _database_timestamp(row[8])
        feed_created_at = _database_timestamp(row[11])
        feed_updated_at = _database_timestamp(row[12])
        profile_created_at = _database_timestamp(row[19])
        profile_updated_at = _database_timestamp(row[20])
        if (
            profile_created_at != profile["createdAt"]
            or profile_updated_at != profile["updatedAt"]
            or registration_created_at != feed_created_at
        ):
            raise ValueError
        _feed_id(row[1])
    except (
        TypeError,
        ValueError,
        PublishedNoticeSubscriptionValidationError,
        PublishedNoticeSubscriptionIntegrityError,
    ):
        raise PublishedNoticeSubscriptionIntegrityError(
            "published-notice subscription integrity failed"
        ) from None
    return _PersistedSubscription(
        profile=profile,
        profile_fingerprint=fingerprint,
        feed_id=str(row[1]),
        feed_status=str(row[5]),
        token_hash=token_hash,
        registration_created_at=registration_created_at,
        feed_created_at=feed_created_at,
        feed_updated_at=feed_updated_at,
        token_rotated_at=token_rotated_at,
    )


def _status(value: _PersistedSubscription) -> PublishedNoticeSubscriptionStatus:
    return PublishedNoticeSubscriptionStatus(
        profile_id=value.profile_id,
        profile_revision=value.profile_revision,
        feed_id=value.feed_id,
        calendar_name=value.calendar_name,
        board_ids=value.board_ids,
        status=value.feed_status,
        token_fingerprint=value.token_hash[:12],
        created_at=value.feed_created_at,
        updated_at=value.feed_updated_at,
        token_rotated_at=value.token_rotated_at,
    )


def _provision(
    value: _PersistedSubscription,
    *,
    raw_token: str,
    issued_at: str,
) -> PublishedNoticeSubscriptionProvision:
    return PublishedNoticeSubscriptionProvision(
        profile_id=value.profile_id,
        profile_revision=value.profile_revision,
        feed_id=value.feed_id,
        calendar_name=value.calendar_name,
        board_ids=value.board_ids,
        status=value.feed_status,
        token_fingerprint=value.token_hash[:12],
        subscription_path=f"/calendar/published/{raw_token}.ics",
        issued_at=issued_at,
    )


def create_published_notice_subscription(
    *,
    database_url: str,
    calendar_name: str,
    board_ids: Sequence[str],
    connection_factory: Callable[[], object] | None = None,
    token_factory: Callable[[], str] | None = None,
    profile_id_factory: Callable[[], str] | None = None,
    feed_id_factory: Callable[[], str] | None = None,
    now: Callable[[], str] | None = None,
) -> PublishedNoticeSubscriptionProvision:
    name = _calendar_name(calendar_name)
    boards = _board_ids(board_ids)
    issued_at, _issued = _timestamp(now)
    profile_id = _generated_id(
        profile_id_factory,
        prefix="subprof",
        validator=_profile_id,
    )
    feed_id = _generated_id(feed_id_factory, prefix="feed", validator=_feed_id)
    raw_token = _generated_token(token_factory)
    token_hash = sha256(raw_token.encode("utf-8")).hexdigest()
    profile = _profile_payload(
        profile_id=profile_id,
        profile_revision=1,
        calendar_name=name,
        board_ids=boards,
        created_at=issued_at,
        updated_at=issued_at,
    )
    fingerprint = _profile_fingerprint(profile)
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        from psycopg.types.json import Jsonb

        with connection.transaction(), connection.cursor() as cursor:
            _write_settings(cursor)
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"noticepilot:published-notice-subscription:{profile_id}",),
            )
            cursor.execute(
                "INSERT INTO noticepilot.subscription_profile_revision "
                "(profile_id,profile_revision,institution_id,status,"
                "profile_fingerprint_sha256,payload,created_at,updated_at) "
                "VALUES (%s,1,'kangwon','active',%s,%s,%s,%s)",
                (profile_id, fingerprint, Jsonb(profile), issued_at, issued_at),
            )
            cursor.execute(
                "INSERT INTO noticepilot.subscription_profile_head "
                "(profile_id,current_revision,status,updated_at) "
                "VALUES (%s,1,'active',%s)",
                (profile_id, issued_at),
            )
            cursor.execute(
                "INSERT INTO noticepilot.subscription_feed "
                "(feed_id,profile_id,current_snapshot_id,calendar_name,status,"
                "token_hash_sha256,token_prefix,token_rotated_at,etag,created_at,updated_at) "
                "VALUES (%s,%s,NULL,%s,'active',%s,NULL,%s,NULL,%s,%s)",
                (feed_id, profile_id, name, token_hash, issued_at, issued_at, issued_at),
            )
            cursor.execute(
                "INSERT INTO noticepilot.published_notice_feed_registration "
                "(feed_id,profile_id,created_at) VALUES (%s,%s,%s)",
                (feed_id, profile_id, issued_at),
            )
            row = _select_by_profile(cursor, profile_id, for_update=False)
            persisted = _persisted(row)
    except (
        PublishedNoticeSubscriptionValidationError,
        PublishedNoticeSubscriptionConflictError,
        PublishedNoticeSubscriptionIntegrityError,
    ):
        raise
    except Exception:
        raise PublishedNoticeSubscriptionUnavailableError(
            "published-notice subscription database is unavailable"
        ) from None
    finally:
        _safe_close(connection)
    return _provision(persisted, raw_token=raw_token, issued_at=issued_at)


def get_published_notice_subscription_status(
    *,
    database_url: str,
    profile_id: str,
    connection_factory: Callable[[], object] | None = None,
) -> PublishedNoticeSubscriptionStatus:
    identity = _profile_id(profile_id)
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        with connection.cursor() as cursor:
            row = _select_by_profile(cursor, identity, for_update=False)
        if row is None:
            raise PublishedNoticeSubscriptionNotFoundError(
                "published-notice subscription was not found"
            )
        return _status(_persisted(row))
    except (
        PublishedNoticeSubscriptionNotFoundError,
        PublishedNoticeSubscriptionIntegrityError,
    ):
        raise
    except Exception:
        raise PublishedNoticeSubscriptionUnavailableError(
            "published-notice subscription database is unavailable"
        ) from None
    finally:
        _safe_close(connection)


def resolve_published_notice_subscription(
    *,
    database_url: str,
    token: str,
    connection_factory: Callable[[], object] | None = None,
) -> ResolvedPublishedNoticeSubscription | None:
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        return None
    token_hash = sha256(token.encode("utf-8")).hexdigest()
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        with connection.cursor() as cursor:
            row = _select_by_token_hash(cursor, token_hash)
        if row is None:
            return None
        persisted = _persisted(row)
        if persisted.feed_status != "active":
            return None
        return ResolvedPublishedNoticeSubscription(
            profile_id=persisted.profile_id,
            profile_revision=persisted.profile_revision,
            feed_id=persisted.feed_id,
            calendar_name=persisted.calendar_name,
            board_ids=persisted.board_ids,
            status=persisted.feed_status,
        )
    except PublishedNoticeSubscriptionIntegrityError:
        raise
    except Exception:
        raise PublishedNoticeSubscriptionUnavailableError(
            "published-notice subscription database is unavailable"
        ) from None
    finally:
        _safe_close(connection)


def replace_published_notice_subscription_profile(
    *,
    database_url: str,
    profile_id: str,
    expected_profile_revision: int,
    calendar_name: str,
    board_ids: Sequence[str],
    connection_factory: Callable[[], object] | None = None,
    now: Callable[[], str] | None = None,
) -> PublishedNoticeSubscriptionStatus:
    identity = _profile_id(profile_id)
    if (
        isinstance(expected_profile_revision, bool)
        or not isinstance(expected_profile_revision, int)
        or expected_profile_revision < 1
    ):
        raise PublishedNoticeSubscriptionValidationError(
            "invalid expected profile revision"
        )
    name = _calendar_name(calendar_name)
    boards = _board_ids(board_ids)
    updated_at, updated_time = _timestamp(now)
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        from psycopg.types.json import Jsonb

        with connection.transaction(), connection.cursor() as cursor:
            _write_settings(cursor)
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"noticepilot:published-notice-subscription:{identity}",),
            )
            row = _select_by_profile(cursor, identity, for_update=True)
            if row is None:
                raise PublishedNoticeSubscriptionNotFoundError(
                    "published-notice subscription was not found"
                )
            current = _persisted(row)
            if current.calendar_name == name and current.board_ids == boards:
                return _status(current)
            if current.profile_revision != expected_profile_revision:
                raise PublishedNoticeSubscriptionConflictError(
                    "published-notice profile revision is stale"
                )
            _current_updated_text, current_updated = _normalized_timestamp(
                current.profile["updatedAt"]
            )
            _feed_updated_text, feed_updated = _normalized_timestamp(
                current.feed_updated_at
            )
            if updated_time <= current_updated or updated_time <= feed_updated:
                raise PublishedNoticeSubscriptionValidationError(
                    "profile update timestamp must advance"
                )
            next_revision = current.profile_revision + 1
            profile = _profile_payload(
                profile_id=identity,
                profile_revision=next_revision,
                calendar_name=name,
                board_ids=boards,
                created_at=str(current.profile["createdAt"]),
                updated_at=updated_at,
            )
            cursor.execute(
                "INSERT INTO noticepilot.subscription_profile_revision "
                "(profile_id,profile_revision,institution_id,status,"
                "profile_fingerprint_sha256,payload,created_at,updated_at) "
                "VALUES (%s,%s,'kangwon','active',%s,%s,%s,%s)",
                (
                    identity,
                    next_revision,
                    _profile_fingerprint(profile),
                    Jsonb(profile),
                    profile["createdAt"],
                    updated_at,
                ),
            )
            cursor.execute(
                "UPDATE noticepilot.subscription_profile_head "
                "SET current_revision=%s,status='active',updated_at=%s "
                "WHERE profile_id=%s",
                (next_revision, updated_at, identity),
            )
            cursor.execute(
                "UPDATE noticepilot.subscription_feed "
                "SET calendar_name=%s,updated_at=%s WHERE feed_id=%s",
                (name, updated_at, current.feed_id),
            )
            replaced = _persisted(
                _select_by_profile(cursor, identity, for_update=False)
            )
        return _status(replaced)
    except (
        PublishedNoticeSubscriptionValidationError,
        PublishedNoticeSubscriptionConflictError,
        PublishedNoticeSubscriptionNotFoundError,
        PublishedNoticeSubscriptionIntegrityError,
    ):
        raise
    except Exception:
        raise PublishedNoticeSubscriptionUnavailableError(
            "published-notice subscription database is unavailable"
        ) from None
    finally:
        _safe_close(connection)


def rotate_published_notice_subscription_capability(
    *,
    database_url: str,
    profile_id: str,
    connection_factory: Callable[[], object] | None = None,
    token_factory: Callable[[], str] | None = None,
    now: Callable[[], str] | None = None,
) -> PublishedNoticeSubscriptionProvision:
    identity = _profile_id(profile_id)
    raw_token = _generated_token(token_factory)
    token_hash = sha256(raw_token.encode("utf-8")).hexdigest()
    rotated_at, rotated_time = _timestamp(now)
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        with connection.transaction(), connection.cursor() as cursor:
            _write_settings(cursor)
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"noticepilot:published-notice-subscription:{identity}",),
            )
            row = _select_by_profile(cursor, identity, for_update=True)
            if row is None:
                raise PublishedNoticeSubscriptionNotFoundError(
                    "published-notice subscription was not found"
                )
            current = _persisted(row)
            if token_hash == current.token_hash:
                raise PublishedNoticeSubscriptionConflictError(
                    "replacement capability must be new"
                )
            _updated_text, current_updated = _normalized_timestamp(
                current.feed_updated_at
            )
            _rotated_text, current_rotated = _normalized_timestamp(
                current.token_rotated_at
            )
            if rotated_time <= current_updated or rotated_time <= current_rotated:
                raise PublishedNoticeSubscriptionValidationError(
                    "capability rotation timestamp must advance"
                )
            cursor.execute(
                "UPDATE noticepilot.subscription_feed "
                "SET status='active',token_hash_sha256=%s,token_prefix=NULL,"
                "token_rotated_at=%s,etag=NULL,updated_at=%s WHERE feed_id=%s",
                (token_hash, rotated_at, rotated_at, current.feed_id),
            )
            rotated = _persisted(
                _select_by_profile(cursor, identity, for_update=False)
            )
        return _provision(rotated, raw_token=raw_token, issued_at=rotated_at)
    except (
        PublishedNoticeSubscriptionValidationError,
        PublishedNoticeSubscriptionConflictError,
        PublishedNoticeSubscriptionNotFoundError,
        PublishedNoticeSubscriptionIntegrityError,
    ):
        raise
    except Exception:
        raise PublishedNoticeSubscriptionUnavailableError(
            "published-notice subscription database is unavailable"
        ) from None
    finally:
        _safe_close(connection)


def revoke_published_notice_subscription(
    *,
    database_url: str,
    profile_id: str,
    connection_factory: Callable[[], object] | None = None,
    now: Callable[[], str] | None = None,
) -> PublishedNoticeSubscriptionStatus:
    identity = _profile_id(profile_id)
    revoked_at, revoked_time = _timestamp(now)
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        with connection.transaction(), connection.cursor() as cursor:
            _write_settings(cursor)
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"noticepilot:published-notice-subscription:{identity}",),
            )
            row = _select_by_profile(cursor, identity, for_update=True)
            if row is None:
                raise PublishedNoticeSubscriptionNotFoundError(
                    "published-notice subscription was not found"
                )
            current = _persisted(row)
            if current.feed_status == "revoked":
                return _status(current)
            _updated_text, current_updated = _normalized_timestamp(
                current.feed_updated_at
            )
            if revoked_time <= current_updated:
                raise PublishedNoticeSubscriptionValidationError(
                    "revocation timestamp must advance"
                )
            cursor.execute(
                "UPDATE noticepilot.subscription_feed "
                "SET status='revoked',updated_at=%s WHERE feed_id=%s",
                (revoked_at, current.feed_id),
            )
            revoked = _persisted(
                _select_by_profile(cursor, identity, for_update=False)
            )
        return _status(revoked)
    except (
        PublishedNoticeSubscriptionValidationError,
        PublishedNoticeSubscriptionNotFoundError,
        PublishedNoticeSubscriptionIntegrityError,
    ):
        raise
    except Exception:
        raise PublishedNoticeSubscriptionUnavailableError(
            "published-notice subscription database is unavailable"
        ) from None
    finally:
        _safe_close(connection)


__all__ = [
    "PublishedNoticeSubscriptionConflictError",
    "PublishedNoticeSubscriptionIntegrityError",
    "PublishedNoticeSubscriptionNotFoundError",
    "PublishedNoticeSubscriptionProvision",
    "PublishedNoticeSubscriptionStatus",
    "PublishedNoticeSubscriptionUnavailableError",
    "PublishedNoticeSubscriptionValidationError",
    "ResolvedPublishedNoticeSubscription",
    "canonical_profile_bytes",
    "create_published_notice_subscription",
    "get_published_notice_subscription_status",
    "replace_published_notice_subscription_profile",
    "resolve_published_notice_subscription",
    "revoke_published_notice_subscription",
    "rotate_published_notice_subscription_capability",
]
