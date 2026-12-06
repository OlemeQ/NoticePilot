"""Strict merge foundation for legacy and QRS academic direct-feed records."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import re

from noticepilot_postgres_persistence import canonical_sha256
from noticepilot_qrs_direct_feed import DirectFeedMergeRecord
from noticepilot_direct_feed_ics import DirectFeedEvent


class DirectFeedMergeError(RuntimeError):
    pass


class DirectFeedMergeIntegrityError(DirectFeedMergeError):
    pass


class DirectFeedMergeUnavailableError(DirectFeedMergeError):
    pass


_INTEGRITY_MESSAGE = "direct feed merge storage integrity failed"
_UNAVAILABLE_MESSAGE = "direct feed merge database is unavailable"
_CONFLICT_MESSAGE = "direct feed event source conflict"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ROW_COLUMNS = (
    "calendar_event_id",
    "active_revision_id",
    "head_generation",
    "academic_scope_id",
    "subscription_bundle",
    "projection_digest",
    "activation_head_generation",
    "event_payload",
    "revision_payload",
)
_QUERY = """
SELECT
  b.calendar_event_id AS calendar_event_id,
  h.active_revision_id AS active_revision_id,
  h.head_generation AS head_generation,
  b.academic_scope_id AS academic_scope_id,
  b.subscription_bundle AS subscription_bundle,
  b.projection_digest AS projection_digest,
  a.head_generation AS activation_head_generation,
  a.event_payload AS event_payload,
  a.revision_payload AS revision_payload
FROM noticepilot.academic_source_event_binding AS b
LEFT JOIN noticepilot.academic_calendar_event_head AS h
  ON h.calendar_event_id = b.calendar_event_id
LEFT JOIN noticepilot.academic_calendar_event_activation AS a
  ON a.calendar_event_id = h.calendar_event_id
 AND a.revision_id = h.active_revision_id
WHERE b.calendar_event_id = ANY(%s)
ORDER BY b.calendar_event_id
"""


def _integrity() -> DirectFeedMergeIntegrityError:
    return DirectFeedMergeIntegrityError(_INTEGRITY_MESSAGE)


def _row_mapping(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        if not set(_ROW_COLUMNS).issubset(value):
            raise _integrity()
        return {column: value[column] for column in _ROW_COLUMNS}
    if not isinstance(value, (tuple, list)) or len(value) != len(_ROW_COLUMNS):
        raise _integrity()
    return dict(zip(_ROW_COLUMNS, value, strict=True))


def _positive_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _integrity()
    return value


def _connect(database_url: str) -> object:
    if not isinstance(database_url, str) or not database_url:
        raise RuntimeError("database unavailable")
    import psycopg  # pylint: disable=import-outside-toplevel

    return psycopg.connect(
        database_url,
        connect_timeout=5,
        application_name="noticepilot_direct_feed_merge_v01",
    )


def _safe_close(connection: object | None) -> None:
    if connection is None:
        return
    try:
        connection.close()
    except Exception:
        pass


def _read_metadata_rows(
    *,
    database_url: str,
    event_ids: tuple[str, ...],
    connection_factory: Callable[[], object] | None,
) -> object:
    connection = None
    try:
        connection = (
            connection_factory()
            if connection_factory is not None
            else _connect(database_url)
        )
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute("SET LOCAL statement_timeout = '10s'")
                cursor.execute("SET LOCAL lock_timeout = '3s'")
                cursor.execute(
                    "SET LOCAL idle_in_transaction_session_timeout = '10s'"
                )
                cursor.execute("SET LOCAL TIME ZONE 'UTC'")
                cursor.execute(_QUERY, (list(event_ids),))
                return cursor.fetchall()
    except Exception:
        raise DirectFeedMergeUnavailableError(_UNAVAILABLE_MESSAGE) from None
    finally:
        _safe_close(connection)


def _validate_metadata_row(
    row: Mapping[str, object],
    *,
    expected_event_id: str,
) -> None:
    calendar_event_id = row["calendar_event_id"]
    active_revision_id = row["active_revision_id"]
    projection_digest = row["projection_digest"]
    event_payload = row["event_payload"]
    revision_payload = row["revision_payload"]
    if (
        calendar_event_id != expected_event_id
        or not isinstance(active_revision_id, str)
        or not active_revision_id
        or not isinstance(row["academic_scope_id"], str)
        or not row["academic_scope_id"]
        or not isinstance(row["subscription_bundle"], str)
        or not row["subscription_bundle"]
        or not isinstance(projection_digest, str)
        or not _SHA256.fullmatch(projection_digest)
        or not isinstance(event_payload, Mapping)
        or not isinstance(revision_payload, Mapping)
    ):
        raise _integrity()
    try:
        projection_fingerprint = canonical_sha256(
            revision_payload.get("projection")
        )
    except (TypeError, ValueError):
        raise _integrity() from None
    if (
        _positive_int(row["head_generation"])
        != _positive_int(row["activation_head_generation"])
        or event_payload.get("calendarEventId") != calendar_event_id
        or event_payload.get("activeRevisionId") != active_revision_id
        or revision_payload.get("revisionId") != active_revision_id
        or revision_payload.get("calendarEventId") != calendar_event_id
        or not isinstance(revision_payload.get("projection"), Mapping)
        or projection_fingerprint != projection_digest
    ):
        raise _integrity()


def load_legacy_direct_feed_merge_records(
    *,
    database_url: str,
    legacy_events: Sequence[DirectFeedEvent],
    connection_factory: Callable[[], object] | None = None,
) -> tuple[DirectFeedMergeRecord, ...]:
    if not legacy_events:
        return ()
    event_ids = tuple(event.calendar_event_id for event in legacy_events)
    raw_rows = _read_metadata_rows(
        database_url=database_url,
        event_ids=event_ids,
        connection_factory=connection_factory,
    )
    if not isinstance(raw_rows, (tuple, list)):
        raise _integrity()
    rows_by_id: dict[str, list[dict[str, object]]] = {}
    requested_ids = set(event_ids)
    for raw_row in raw_rows:
        row = _row_mapping(raw_row)
        calendar_event_id = row["calendar_event_id"]
        if not isinstance(calendar_event_id, str) or calendar_event_id not in requested_ids:
            raise _integrity()
        rows_by_id.setdefault(calendar_event_id, []).append(row)

    records: list[DirectFeedMergeRecord] = []
    for event in legacy_events:
        matching_rows = rows_by_id.get(event.calendar_event_id, [])
        if len(matching_rows) != 1:
            raise _integrity()
        row = matching_rows[0]
        _validate_metadata_row(row, expected_event_id=event.calendar_event_id)
        records.append(DirectFeedMergeRecord(
            event=event,
            active_revision_id=str(row["active_revision_id"]),
            academic_scope_id=str(row["academic_scope_id"]),
            subscription_bundle=str(row["subscription_bundle"]),
            projection_fingerprint_sha256=str(row["projection_digest"]),
        ))
    return tuple(records)


def _source_records_by_id(
    records: Sequence[DirectFeedMergeRecord],
) -> dict[str, DirectFeedMergeRecord]:
    by_id: dict[str, DirectFeedMergeRecord] = {}
    for record in records:
        if (
            not isinstance(record, DirectFeedMergeRecord)
            or not isinstance(record.event, DirectFeedEvent)
            or not isinstance(record.event.calendar_event_id, str)
            or not record.event.calendar_event_id
        ):
            raise _integrity()
        event_id = record.event.calendar_event_id
        if event_id in by_id:
            raise _integrity()
        by_id[event_id] = record
    return by_id


def merge_direct_feed_records(
    legacy_records: Sequence[DirectFeedMergeRecord],
    qrs_records: Sequence[DirectFeedMergeRecord],
) -> tuple[DirectFeedEvent, ...]:
    legacy_by_id = _source_records_by_id(legacy_records)
    qrs_by_id = _source_records_by_id(qrs_records)
    events = [record.event for record in legacy_records]
    for record in qrs_records:
        event_id = record.event.calendar_event_id
        legacy_record = legacy_by_id.get(event_id)
        if legacy_record is None:
            events.append(record.event)
        elif legacy_record != record:
            raise DirectFeedMergeIntegrityError(_CONFLICT_MESSAGE) from None
    return tuple(events)


__all__ = [
    "DirectFeedMergeError",
    "DirectFeedMergeIntegrityError",
    "DirectFeedMergeUnavailableError",
    "load_legacy_direct_feed_merge_records",
    "merge_direct_feed_records",
]
