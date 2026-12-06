#!/usr/bin/env python3
"""Canonical, capability-safe fingerprint for the official academic calendar."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import struct
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ACADEMIC_ISOLATION_SCHEMA_VERSION = (
    "noticepilot.publishedNoticeAcademicIsolationFingerprint.v0.1"
)
ACADEMIC_EVIDENCE_SCHEMA_VERSION = (
    "noticepilot.academicIsolationEvidence.v0.1"
)
_COMPONENT_ORDER = (
    "academicDatabase",
    "subscription",
    "events",
    "qrs",
    "httpHeaders",
    "ics",
    "calendarRegistration",
)
_HTTP_HEADER_KEYS = frozenset(
    {
        "Content-Type",
        "Content-Length",
        "Cache-Control",
        "Content-Security-Policy",
        "Referrer-Policy",
        "X-Content-Type-Options",
    }
)
_CALENDAR_KEYS = frozenset(
    {"name", "enabled", "location", "refreshIntervalSeconds", "urlSha256"}
)
_EVIDENCE_KEYS = frozenset(
    {"schemaVersion", "httpHeaders", "icsBodyBase64", "calendarRegistration"}
)
_QRS_TABLE_KEYS = frozenset(
    {
        "academic_live_source_capture",
        "academic_live_source_capture_item",
        "academic_live_source_authority_binding",
        "academic_authority_source_link",
        "academic_authority_activation_receipt",
    }
)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_RAW_SECRET_KEY = re.compile(
    r"(?:raw.*token|token.*raw|capability.*token|subscription.*path|capability.*url|password|credential|authorization|cookie|secret)",
    re.IGNORECASE,
)
_CAPABILITY_PATH = re.compile(
    rb"/(?:calendar|api)/(?:academic|postgres|subscription)[^\r\n ]*[A-Za-z0-9_-]{32,}",
    re.IGNORECASE,
)
MAX_EVIDENCE_BYTES = 4 * 1024 * 1024
ACADEMIC_EVIDENCE_WRITE_RESULT_SCHEMA_VERSION = (
    "noticepilot.academicIsolationEvidenceWriteResult.v0.1"
)


class AcademicIsolationFingerprintError(RuntimeError):
    """Stable failure that never contains database, URL, or capability text."""

    def __init__(self, code: str = "academic_fingerprint_invalid") -> None:
        super().__init__(code)
        self.code = code


def _fail(code: str = "academic_fingerprint_invalid") -> None:
    raise AcademicIsolationFingerprintError(code)


def canonical_length_prefixed_bytes(values: Sequence[bytes]) -> bytes:
    """Frame byte strings with unsigned 64-bit big-endian lengths."""

    if isinstance(values, (str, bytes, bytearray)) or not isinstance(
        values, Sequence
    ):
        _fail()
    result = bytearray()
    for value in values:
        if not isinstance(value, bytes):
            _fail()
        result.extend(struct.pack(">Q", len(value)))
        result.extend(value)
    return bytes(result)


def _canonical_json_bytes(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError):
        _fail()


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _exact_mapping(value: object, keys: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        _fail()
    return value


def _redact_row_value(value: object, *, key: str | None = None) -> object:
    if key is not None and _RAW_SECRET_KEY.search(key):
        _fail("academic_capability_material_rejected")
    if isinstance(value, Mapping):
        return {
            str(item_key): _redact_row_value(item_value, key=str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [_redact_row_value(item) for item in value]
    if isinstance(value, tuple):
        return [_redact_row_value(item) for item in value]
    if key is not None and "url" in key.casefold():
        if value is None:
            return None
        if not isinstance(value, str) or not value:
            _fail()
        return {"sha256": hashlib.sha256(value.encode("utf-8")).hexdigest()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    _fail()


def _normalized_tables(value: object) -> dict[str, tuple[bytes, ...]]:
    if not isinstance(value, Mapping) or not value:
        _fail()
    result: dict[str, tuple[bytes, ...]] = {}
    for table, rows in value.items():
        if (
            not isinstance(table, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]*", table)
            or isinstance(rows, (str, bytes, bytearray))
            or not isinstance(rows, Sequence)
        ):
            _fail()
        encoded: list[bytes] = []
        for row in rows:
            if not isinstance(row, Mapping):
                _fail()
            encoded.append(_canonical_json_bytes(_redact_row_value(row)))
        result[table] = tuple(sorted(encoded))
    return dict(sorted(result.items()))


def _table_component(value: object) -> tuple[bytes, int]:
    tables = _normalized_tables(value)
    chunks: list[bytes] = []
    row_count = 0
    for table, rows in tables.items():
        chunks.extend(
            (
                table.encode("utf-8"),
                str(len(rows)).encode("ascii"),
                *rows,
            )
        )
        row_count += len(rows)
    return canonical_length_prefixed_bytes(tuple(chunks)), row_count


def _validate_headers(value: object, body: bytes) -> dict[str, str]:
    headers = _exact_mapping(value, _HTTP_HEADER_KEYS)
    if any(not isinstance(item, str) for item in headers.values()):
        _fail()
    normalized = {key: str(headers[key]) for key in sorted(headers)}
    if (
        normalized["Content-Type"] != "text/calendar; charset=utf-8"
        or normalized["Content-Length"] != str(len(body))
        or normalized["Cache-Control"] != "no-store"
        or normalized["Content-Security-Policy"] != "default-src 'none'"
        or normalized["Referrer-Policy"] != "no-referrer"
        or normalized["X-Content-Type-Options"] != "nosniff"
    ):
        _fail()
    return normalized


def _validate_ics(value: object) -> bytes:
    if (
        not isinstance(value, bytes)
        or not value.startswith(b"BEGIN:VCALENDAR\r\n")
        or not value.endswith(b"END:VCALENDAR\r\n")
        or _CAPABILITY_PATH.search(value) is not None
        or value.count(b"BEGIN:VEVENT\r\n") < 10
    ):
        _fail()
    try:
        value.decode("utf-8")
    except UnicodeError:
        _fail()
    return value


def _field(row: Mapping[str, object], *names: str) -> object:
    for name in names:
        if name in row:
            return row[name]
    return None


def _validate_subscription_state(value: object) -> None:
    if not isinstance(value, Mapping) or set(value) != {
        "academic_direct_feed_registration",
        "subscription_profile_revision",
        "subscription_profile_head",
        "subscription_feed",
    }:
        _fail()
    for rows in value.values():
        if (
            isinstance(rows, (str, bytes, bytearray))
            or not isinstance(rows, Sequence)
            or any(not isinstance(row, Mapping) for row in rows)
        ):
            _fail()
    registrations = value["academic_direct_feed_registration"]
    revisions = value["subscription_profile_revision"]
    heads = value["subscription_profile_head"]
    feeds = value["subscription_feed"]
    if len(registrations) != 1 or len(heads) != 1 or len(feeds) != 1 or not revisions:
        _fail()
    registration = registrations[0]
    head = heads[0]
    feed = feeds[0]
    feed_id = _field(feed, "feedId", "feed_id")
    profile_id = _field(feed, "profileId", "profile_id")
    token_hash = _field(feed, "tokenHashSha256", "token_hash_sha256")
    token_prefix = _field(feed, "tokenPrefix", "token_prefix")
    calendar_name = _field(feed, "calendarName", "calendar_name")
    current_revision = _field(head, "currentRevision", "current_revision")
    active_revision = next(
        (
            row
            for row in revisions
            if _field(row, "profileId", "profile_id") == profile_id
            and _field(row, "profileRevision", "profile_revision")
            == current_revision
        ),
        None,
    )
    if isinstance(active_revision, Mapping):
        profile_payload = _field(active_revision, "payload")
        if isinstance(profile_payload, str):
            try:
                profile_payload = json.loads(profile_payload)
            except ValueError:
                _fail()
        profile_calendar_name = (
            _field(active_revision, "calendarName")
            if not isinstance(profile_payload, Mapping)
            else _field(profile_payload, "calendarName")
        )
    else:
        profile_calendar_name = None
    if (
        not isinstance(feed_id, str)
        or not isinstance(profile_id, str)
        or _field(registration, "feedId", "feed_id") != feed_id
        or _field(registration, "profileId", "profile_id") != profile_id
        or _field(head, "profileId", "profile_id") != profile_id
        or _field(head, "status") != "active"
        or _field(feed, "status") != "active"
        or calendar_name != "강원대학교 공식 학사일정"
        or profile_calendar_name != "강원대학교 공식 학사일정"
        or not isinstance(token_hash, str)
        or _SHA256_RE.fullmatch(token_hash) is None
        or (
            token_prefix is not None
            and (
                not isinstance(token_prefix, str)
                or re.fullmatch(r"[0-9a-f]{12}", token_prefix) is None
            )
        )
    ):
        _fail()


def _validate_qrs_state(value: object) -> None:
    if (
        not isinstance(value, Mapping)
        or not value
        or not set(value).issubset(_QRS_TABLE_KEYS)
    ):
        _fail()
    row_count = 0
    for rows in value.values():
        if (
            isinstance(rows, (str, bytes, bytearray))
            or not isinstance(rows, Sequence)
            or any(not isinstance(row, Mapping) for row in rows)
        ):
            _fail()
        row_count += len(rows)
    if row_count == 0:
        return
    boards: set[str] = set()

    def inspect(item: object, key: str | None = None) -> None:
        if isinstance(item, Mapping):
            for child_key, child in item.items():
                inspect(child, str(child_key))
            return
        if isinstance(item, (list, tuple)):
            for child in item:
                inspect(child, key)
            return
        if key in {"boardId", "board_id"} and item in {"714", "873"}:
            boards.add(str(item))
        if key in {"sourceIdentityKey", "source_identity_key"} and isinstance(item, str):
            for board_id in ("714", "873"):
                if f":{board_id}:" in item:
                    boards.add(board_id)

    inspect(value)
    if boards != {"714", "873"}:
        _fail()


def _validate_calendar_registration(value: object) -> dict[str, object]:
    item = _exact_mapping(value, _CALENDAR_KEYS)
    if (
        item["name"] != "강원대학교 공식 학사일정"
        or item["enabled"] is not True
        or item["location"] != "On My Mac"
        or item["refreshIntervalSeconds"] != 300
        or not isinstance(item["urlSha256"], str)
        or _SHA256_RE.fullmatch(item["urlSha256"]) is None
    ):
        _fail()
    return dict(item)


@dataclass(frozen=True, slots=True)
class AcademicIsolationFingerprint:
    schema_version: str
    parent_seed_count: int
    component_bytes: Mapping[str, bytes]
    component_row_counts: Mapping[str, int]
    component_sha256: Mapping[str, str]
    bundle_bytes: bytes
    bundle_sha256: str
    ics_bytes: bytes
    calendar_registration: Mapping[str, object]

    def __post_init__(self) -> None:
        if (
            self.schema_version != ACADEMIC_ISOLATION_SCHEMA_VERSION
            or self.parent_seed_count != 10
            or tuple(self.component_bytes) != _COMPONENT_ORDER
            or tuple(self.component_row_counts) != _COMPONENT_ORDER
            or tuple(self.component_sha256) != _COMPONENT_ORDER
            or any(
                self.component_sha256[name]
                != _sha256_bytes(self.component_bytes[name])
                for name in _COMPONENT_ORDER
            )
            or self.bundle_sha256 != _sha256_bytes(self.bundle_bytes)
            or self.component_bytes["ics"]
            != canonical_length_prefixed_bytes((self.ics_bytes,))
            or _validate_calendar_registration(self.calendar_registration)
            != self.calendar_registration
        ):
            _fail()

    def manifest(self) -> dict[str, object]:
        return {
            "schemaVersion": self.schema_version,
            "parentSeedCount": self.parent_seed_count,
            "components": [
                {
                    "name": name,
                    "rowCount": self.component_row_counts[name],
                    "sha256": self.component_sha256[name],
                    "byteLength": len(self.component_bytes[name]),
                }
                for name in _COMPONENT_ORDER
            ],
            "bundleSha256": self.bundle_sha256,
            "bundleByteLength": len(self.bundle_bytes),
            "calendarRegistration": dict(self.calendar_registration),
        }

    def manifest_json(self) -> str:
        return _canonical_json_bytes(self.manifest()).decode("utf-8") + "\n"


def build_academic_isolation_fingerprint(
    *,
    academic_rows: object,
    subscription_rows: object,
    event_rows: object,
    qrs_rows: object,
    http_headers: object,
    ics_body: object,
    calendar_registration: object,
) -> AcademicIsolationFingerprint:
    academic_tables = _normalized_tables(academic_rows)
    parent_seed_rows = academic_tables.get("academic_public_seed_source")
    if parent_seed_rows is None or len(parent_seed_rows) != 10:
        _fail("academic_parent_seed_count_invalid")
    _validate_subscription_state(subscription_rows)
    _validate_qrs_state(qrs_rows)
    ics = _validate_ics(ics_body)
    headers = _validate_headers(http_headers, ics)
    calendar = _validate_calendar_registration(calendar_registration)
    components: dict[str, bytes] = {}
    counts: dict[str, int] = {}
    for name, rows in (
        ("academicDatabase", academic_rows),
        ("subscription", subscription_rows),
        ("events", event_rows),
        ("qrs", qrs_rows),
    ):
        components[name], counts[name] = _table_component(rows)
    components["httpHeaders"] = canonical_length_prefixed_bytes(
        (_canonical_json_bytes(headers),)
    )
    counts["httpHeaders"] = len(headers)
    components["ics"] = canonical_length_prefixed_bytes((ics,))
    counts["ics"] = 1
    components["calendarRegistration"] = canonical_length_prefixed_bytes(
        (_canonical_json_bytes(calendar),)
    )
    counts["calendarRegistration"] = 1
    ordered_components = {name: components[name] for name in _COMPONENT_ORDER}
    ordered_counts = {name: counts[name] for name in _COMPONENT_ORDER}
    digests = {
        name: _sha256_bytes(ordered_components[name])
        for name in _COMPONENT_ORDER
    }
    bundle_chunks: list[bytes] = [
        ACADEMIC_ISOLATION_SCHEMA_VERSION.encode("utf-8"),
        b"10",
    ]
    for name in _COMPONENT_ORDER:
        bundle_chunks.extend((name.encode("utf-8"), ordered_components[name]))
    bundle_bytes = canonical_length_prefixed_bytes(tuple(bundle_chunks))
    return AcademicIsolationFingerprint(
        schema_version=ACADEMIC_ISOLATION_SCHEMA_VERSION,
        parent_seed_count=10,
        component_bytes=ordered_components,
        component_row_counts=ordered_counts,
        component_sha256=digests,
        bundle_bytes=bundle_bytes,
        bundle_sha256=_sha256_bytes(bundle_bytes),
        ics_bytes=ics,
        calendar_registration=calendar,
    )


def _validate_private_evidence_path(path: Path) -> Path:
    try:
        candidate = Path(path)
        if not candidate.is_absolute() or candidate.parent.is_symlink():
            raise ValueError
        parent = candidate.parent.stat()
        item = candidate.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or stat.S_IMODE(parent.st_mode) != 0o700
            or candidate.is_symlink()
            or not stat.S_ISREG(item.st_mode)
            or item.st_uid != os.getuid()
            or stat.S_IMODE(item.st_mode) != 0o600
            or not 1 <= item.st_size <= MAX_EVIDENCE_BYTES
        ):
            raise ValueError
    except (OSError, TypeError, ValueError):
        _fail("academic_evidence_path_invalid")
    return candidate


def load_private_academic_isolation_evidence(path: Path) -> dict[str, object]:
    source = _validate_private_evidence_path(Path(path))
    try:
        raw = source.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
        item = _exact_mapping(payload, _EVIDENCE_KEYS)
        if item["schemaVersion"] != ACADEMIC_EVIDENCE_SCHEMA_VERSION:
            _fail()
        encoded = item["icsBodyBase64"]
        if (
            not isinstance(encoded, str)
            or len(encoded) == 0
            or len(encoded) % 4 != 0
        ):
            _fail()
        body = base64.b64decode(encoded, validate=True)
        if base64.b64encode(body).decode("ascii") != encoded:
            _fail()
        body = _validate_ics(body)
        headers = _validate_headers(item["httpHeaders"], body)
        calendar = _validate_calendar_registration(item["calendarRegistration"])
        canonical = _canonical_json_bytes(payload) + b"\n"
        if raw != canonical:
            _fail()
        return {
            "httpHeaders": headers,
            "icsBody": body,
            "calendarRegistration": calendar,
        }
    except AcademicIsolationFingerprintError:
        raise
    except (OSError, UnicodeError, ValueError, TypeError):
        _fail("academic_evidence_invalid")


def write_private_academic_isolation_evidence(
    path: Path,
    payload: object,
) -> dict[str, object]:
    """Validate and atomically create one private canonical evidence file."""

    try:
        target = Path(path)
        if not target.is_absolute() or target.parent.is_symlink():
            raise ValueError
        parent = target.parent.stat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or stat.S_IMODE(parent.st_mode) != 0o700
            or target.exists()
            or target.is_symlink()
        ):
            raise ValueError
        encoded = _canonical_json_bytes(payload) + b"\n"
        if not 1 <= len(encoded) <= MAX_EVIDENCE_BYTES:
            raise ValueError
    except (OSError, TypeError, ValueError):
        _fail("academic_evidence_path_invalid")

    temporary = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    descriptor: int | None = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(temporary, flags, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            descriptor = None
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        load_private_academic_isolation_evidence(temporary)
        os.replace(temporary, target)
        _validate_private_evidence_path(target)
    except AcademicIsolationFingerprintError:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except (OSError, TypeError, ValueError):
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        _fail("academic_evidence_write_failed")
    return {
        "schemaVersion": ACADEMIC_EVIDENCE_WRITE_RESULT_SCHEMA_VERSION,
        "state": "ready",
        "contentSha256": _sha256_bytes(encoded),
    }


def _rows_from_query(cursor: Any, query: str, parameters: tuple[object, ...] = ()) -> list[dict[str, object]]:
    cursor.execute(query, parameters)
    result: list[dict[str, object]] = []
    for row in cursor.fetchall():
        if not isinstance(row, tuple) or len(row) != 1:
            _fail("academic_database_invalid")
        value = row[0]
        if isinstance(value, str):
            value = json.loads(value)
        if not isinstance(value, Mapping):
            _fail("academic_database_invalid")
        result.append(dict(value))
    return result


def capture_academic_database_components(
    *,
    database_url: str,
    connection_factory: Callable[[], Any] | None = None,
) -> dict[str, dict[str, list[dict[str, object]]]]:
    """Read all academic-owned state in one repeatable, read-only transaction."""

    if not isinstance(database_url, str) or not database_url:
        _fail("academic_database_invalid")
    if connection_factory is not None and not callable(connection_factory):
        _fail("academic_database_invalid")
    connection = None
    try:
        if connection_factory is None:
            import psycopg

            connection = psycopg.connect(
                database_url,
                connect_timeout=5,
                application_name="noticepilot_academic_isolation_fingerprint_v01",
            )
        else:
            connection = connection_factory()
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            cursor.execute("SET LOCAL lock_timeout = '3s'")
            cursor.execute("SET LOCAL TIME ZONE 'UTC'")
            cursor.execute(
                "SELECT tablename FROM pg_catalog.pg_tables "
                "WHERE schemaname='noticepilot' AND tablename LIKE 'academic_%' "
                "ORDER BY tablename"
            )
            table_rows = cursor.fetchall()
            if not isinstance(table_rows, Sequence) or not table_rows:
                _fail("academic_database_invalid")
            academic: dict[str, list[dict[str, object]]] = {}
            for table_row in table_rows:
                if (
                    not isinstance(table_row, tuple)
                    or len(table_row) != 1
                    or not isinstance(table_row[0], str)
                    or re.fullmatch(r"academic_[a-z0-9_]+", table_row[0]) is None
                ):
                    _fail("academic_database_invalid")
                table = table_row[0]
                academic[table] = _rows_from_query(
                    cursor,
                    f"SELECT to_jsonb(candidate)::text FROM noticepilot.{table} "
                    "AS candidate ORDER BY to_jsonb(candidate)::text",
                )
            academic["academic_public_seed_source"] = _rows_from_query(
                cursor,
                "SELECT to_jsonb(candidate)::text FROM "
                "noticepilot.source_notice AS candidate "
                "WHERE left(candidate.source_notice_id, 14) = 'acadparentsrc_' "
                "ORDER BY candidate.source_notice_id",
            )

            subscription: dict[str, list[dict[str, object]]] = {}
            subscription_queries = {
                "academic_direct_feed_registration": (
                    "SELECT to_jsonb(candidate)::text FROM "
                    "noticepilot.academic_direct_feed_registration AS candidate "
                    "ORDER BY candidate.feed_id"
                ),
                "subscription_profile_revision": (
                    "SELECT to_jsonb(candidate)::text FROM "
                    "noticepilot.subscription_profile_revision AS candidate "
                    "WHERE candidate.profile_id IN (SELECT profile_id FROM "
                    "noticepilot.academic_direct_feed_registration) "
                    "ORDER BY candidate.profile_id,candidate.profile_revision"
                ),
                "subscription_profile_head": (
                    "SELECT to_jsonb(candidate)::text FROM "
                    "noticepilot.subscription_profile_head AS candidate "
                    "WHERE candidate.profile_id IN (SELECT profile_id FROM "
                    "noticepilot.academic_direct_feed_registration) "
                    "ORDER BY candidate.profile_id"
                ),
                "subscription_feed": (
                    "SELECT to_jsonb(candidate)::text FROM "
                    "noticepilot.subscription_feed AS candidate "
                    "WHERE candidate.feed_id IN (SELECT feed_id FROM "
                    "noticepilot.academic_direct_feed_registration) "
                    "ORDER BY candidate.feed_id"
                ),
            }
            for table, query in subscription_queries.items():
                subscription[table] = _rows_from_query(cursor, query)

            events = {
                table: list(academic.get(table, ()))
                for table in (
                    "academic_calendar_event_activation",
                    "academic_calendar_event_head",
                    "academic_authority_event_identity",
                )
            }
            qrs = {
                table: list(academic.get(table, ()))
                for table in (
                    "academic_live_source_capture",
                    "academic_live_source_capture_item",
                    "academic_live_source_authority_binding",
                    "academic_authority_source_link",
                    "academic_authority_activation_receipt",
                )
            }
        return {
            "academicRows": academic,
            "subscriptionRows": subscription,
            "eventRows": events,
            "qrsRows": qrs,
        }
    except AcademicIsolationFingerprintError:
        raise
    except Exception:
        _fail("academic_database_unavailable")
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


def capture_current_academic_isolation_fingerprint() -> AcademicIsolationFingerprint:
    database_url = os.environ.get("NOTICEPILOT_ACADEMIC_DATABASE_URL") or os.environ.get(
        "NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL"
    )
    evidence_path = os.environ.get("NOTICEPILOT_ACADEMIC_ISOLATION_EVIDENCE_PATH")
    if not isinstance(database_url, str) or not database_url or not isinstance(
        evidence_path, str
    ):
        _fail("academic_fingerprint_unavailable")
    database = capture_academic_database_components(database_url=database_url)
    evidence = load_private_academic_isolation_evidence(Path(evidence_path))
    return build_academic_isolation_fingerprint(
        academic_rows=database["academicRows"],
        subscription_rows=database["subscriptionRows"],
        event_rows=database["eventRows"],
        qrs_rows=database["qrsRows"],
        http_headers=evidence["httpHeaders"],
        ics_body=evidence["icsBody"],
        calendar_registration=evidence["calendarRegistration"],
    )


def current_academic_isolation_fingerprint(
    *,
    bundle_factory: Callable[[], AcademicIsolationFingerprint] = (
        capture_current_academic_isolation_fingerprint
    ),
) -> str:
    if not callable(bundle_factory):
        _fail()
    try:
        bundle = bundle_factory()
    except AcademicIsolationFingerprintError:
        raise
    except Exception:
        _fail("academic_fingerprint_unavailable")
    if not isinstance(bundle, AcademicIsolationFingerprint):
        _fail()
    return bundle.bundle_sha256


def main() -> int:
    try:
        if len(sys.argv) != 4 or sys.argv[1:3] != [
            "write-evidence",
            "--evidence-path",
        ]:
            return 64
        raw = sys.stdin.buffer.read(MAX_EVIDENCE_BYTES + 1)
        if not 1 <= len(raw) <= MAX_EVIDENCE_BYTES:
            _fail("academic_evidence_invalid")
        payload = json.loads(raw.decode("utf-8"))
        receipt = write_private_academic_isolation_evidence(
            Path(sys.argv[3]),
            payload,
        )
        sys.stdout.write(_canonical_json_bytes(receipt).decode("utf-8") + "\n")
        return 0
    except (AcademicIsolationFingerprintError, UnicodeError, ValueError, TypeError):
        sys.stderr.write("Academic isolation evidence capture failed.\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "ACADEMIC_ISOLATION_SCHEMA_VERSION",
    "AcademicIsolationFingerprint",
    "AcademicIsolationFingerprintError",
    "build_academic_isolation_fingerprint",
    "canonical_length_prefixed_bytes",
    "capture_academic_database_components",
    "capture_current_academic_isolation_fingerprint",
    "current_academic_isolation_fingerprint",
    "load_private_academic_isolation_evidence",
    "write_private_academic_isolation_evidence",
]
