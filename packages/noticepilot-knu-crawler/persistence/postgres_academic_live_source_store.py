"""PostgreSQL persistence for immutable, unresolved academic source captures."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from noticepilot_postgres_persistence import canonical_json_bytes

from .academic_live_source_store import (
    AcademicLiveSourceAmbiguousCommitError,
    AcademicLiveSourceCaptureRequest,
    AcademicLiveSourceCaptureResult,
    AcademicLiveSourceConflictError,
    AcademicLiveSourceError,
    AcademicLiveSourceIntegrityError,
    AcademicLiveSourceUnavailableError,
    AcademicLiveSourceValidationError,
    NormalizedAcademicLiveSourceCapture,
    validate_academic_live_source_capture_request,
)


ACADEMIC_LIVE_SOURCE_MIGRATION_VERSION = "0006_academic_live_source_observation"
_CAPTURE_TABLE = "noticepilot.academic_live_source_capture"
_ITEM_TABLE = "noticepilot.academic_live_source_capture_item"
_FAILURE_POINTS = {
    "after_capture_insert", "after_first_item_insert", "after_all_items_insert",
    "before_commit", "after_commit",
}


class AcademicLiveSourceInjectedFailure(AcademicLiveSourceError):
    """Test-only failure proving that an uncommitted observation is absent."""


def _as_mapping(value: object, label: str) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        parsed = json.loads(value)
        if isinstance(parsed, Mapping):
            return parsed
    raise AcademicLiveSourceIntegrityError(f"stored {label} is invalid")


def _same_timestamp(stored: object, requested: str) -> bool:
    """Compare psycopg's datetime result with the request's ISO-8601 text."""
    try:
        stored_value = stored if isinstance(stored, datetime) else datetime.fromisoformat(str(stored).replace("Z", "+00:00"))
        requested_value = datetime.fromisoformat(requested.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    return stored_value == requested_value


class PostgresAcademicLiveSourceStore:
    """Append-only capture store; it has no feed, profile, or activation calls."""

    def __init__(
        self,
        *,
        database_url: str | None = None,
        foundation_root: Path | None = None,
        failure_point: str | None = None,
        connect: Callable[..., Any] | None = None,
    ) -> None:
        self.database_url = database_url or os.environ.get("NOTICEPILOT_ACADEMIC_DATABASE_URL")
        self.foundation_root = foundation_root or Path(__file__).resolve().parents[1]
        if failure_point not in _FAILURE_POINTS and failure_point is not None:
            raise AcademicLiveSourceValidationError("invalid test failure point")
        self.failure_point = failure_point
        self._connect_override = connect

    @property
    def migration_path(self) -> Path:
        return self.foundation_root / "migrations" / "postgresql" / f"{ACADEMIC_LIVE_SOURCE_MIGRATION_VERSION}.sql"

    def _connect(self) -> Any:
        if not isinstance(self.database_url, str) or not self.database_url:
            raise AcademicLiveSourceUnavailableError("academic live-source database operation failed")
        try:
            if self._connect_override is not None:
                connection = self._connect_override(self.database_url)
            else:
                import psycopg  # type: ignore

                connection = psycopg.connect(
                    self.database_url,
                    connect_timeout=5,
                    application_name="noticepilot_academic_live_source_v01",
                )
            with connection.cursor() as cursor:
                cursor.execute("SET TIME ZONE 'UTC'")
            connection.commit()
            return connection
        except AcademicLiveSourceError:
            raise
        except Exception as exc:
            raise AcademicLiveSourceUnavailableError("academic live-source database operation failed") from exc

    @staticmethod
    def _configure_transaction(cursor: Any) -> None:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cursor.execute("SET LOCAL statement_timeout = '10s'")
        cursor.execute("SET LOCAL lock_timeout = '3s'")
        cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")

    @staticmethod
    def _jsonb(value: Mapping[str, object]) -> Any:
        from psycopg.types.json import Jsonb  # type: ignore

        return Jsonb(dict(value))

    def _inject(self, point: str) -> None:
        if self.failure_point == point:
            raise AcademicLiveSourceInjectedFailure(point)

    @staticmethod
    def _same_capture(existing: tuple[Any, ...], normalized: NormalizedAcademicLiveSourceCapture) -> bool:
        (
            capture_row_id, requested_url, effective_url, fetched_at, http_status, content_type,
            etag, last_modified, body_bytes, body_length, body_sha256, parser_name,
            parser_version, item_count, manifest, fingerprint,
        ) = existing
        request = normalized.request
        return (
            capture_row_id == normalized.capture_row_id
            and requested_url == request.requested_url
            and effective_url == request.effective_url
            and _same_timestamp(fetched_at, request.fetched_at)
            and http_status == request.http_status
            and content_type == request.content_type
            and etag == request.etag
            and last_modified == request.last_modified
            and bytes(body_bytes) == request.body_bytes
            and body_length == normalized.body_length
            and body_sha256 == normalized.body_sha256
            and parser_name == request.parser_name
            and parser_version == request.parser_version
            and item_count == len(normalized.items)
            and fingerprint == normalized.capture_fingerprint
            and canonical_json_bytes(_as_mapping(manifest, "capture manifest"))
            == canonical_json_bytes(normalized.capture_manifest)
        )

    def _same_items(self, cursor: Any, normalized: NormalizedAcademicLiveSourceCapture) -> bool:
        cursor.execute(
            f"""
            SELECT capture_item_id, pst_sn, source_url, source_ordinal, source_record, record_fingerprint
            FROM {_ITEM_TABLE}
            WHERE capture_row_id = %s
            ORDER BY source_ordinal, pst_sn
            """,
            (normalized.capture_row_id,),
        )
        rows = cursor.fetchall()
        if len(rows) != len(normalized.items):
            return False
        for stored, expected in zip(rows, normalized.items, strict=True):
            if (
                stored[0] != expected["captureItemId"]
                or stored[1] != expected["pstSn"]
                or stored[2] != expected["sourceUrl"]
                or stored[3] != expected["sourceOrdinal"]
                or stored[5] != expected["recordFingerprint"]
                or canonical_json_bytes(_as_mapping(stored[4], "source record"))
                != canonical_json_bytes(expected["sourceRecord"])
            ):
                return False
        return True

    def _assert_stored_integrity(self, cursor: Any, normalized: NormalizedAcademicLiveSourceCapture) -> None:
        cursor.execute(
            f"""
            SELECT body_length, body_sha256, item_count, capture_manifest, capture_fingerprint,
                   octet_length(body_bytes), encode(sha256(body_bytes), 'hex')
            FROM {_CAPTURE_TABLE}
            WHERE capture_row_id = %s
            """,
            (normalized.capture_row_id,),
        )
        row = cursor.fetchone()
        if row is None:
            raise AcademicLiveSourceIntegrityError("stored capture is missing")
        stored_manifest = _as_mapping(row[3], "capture manifest")
        if (
            row[0] != normalized.body_length or row[1] != normalized.body_sha256
            or row[2] != len(normalized.items) or row[5] != normalized.body_length
            or row[6] != normalized.body_sha256 or row[4] != normalized.capture_fingerprint
            or canonical_json_bytes(stored_manifest) != canonical_json_bytes(normalized.capture_manifest)
            or not self._same_items(cursor, normalized)
        ):
            raise AcademicLiveSourceIntegrityError("stored capture integrity failed")

    def _result(self, status: str, normalized: NormalizedAcademicLiveSourceCapture) -> AcademicLiveSourceCaptureResult:
        return AcademicLiveSourceCaptureResult(
            status=status,
            capture_row_id=normalized.capture_row_id,
            capture_id=normalized.request.capture_id,
            item_count=len(normalized.items),
            body_sha256=normalized.body_sha256,
            capture_fingerprint=normalized.capture_fingerprint,
        )

    def persist(self, request: AcademicLiveSourceCaptureRequest) -> AcademicLiveSourceCaptureResult:
        normalized = validate_academic_live_source_capture_request(request)
        connection = self._connect()
        committed = False
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure_transaction(cursor)
                    lock_key = (
                        f"noticepilot:academic-live-source:{normalized.request.institution_id}:"
                        f"{normalized.request.board_id}:{normalized.request.capture_id}"
                    )
                    cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock_key,))
                    cursor.execute(
                        f"""
                        SELECT capture_row_id, requested_url, effective_url, fetched_at, http_status, content_type,
                               etag, last_modified, body_bytes, body_length, body_sha256, parser_name,
                               parser_version, item_count, capture_manifest, capture_fingerprint
                        FROM {_CAPTURE_TABLE}
                        WHERE institution_id = %s AND board_id = %s AND capture_id = %s
                        FOR UPDATE
                        """,
                        (normalized.request.institution_id, normalized.request.board_id, normalized.request.capture_id),
                    )
                    existing = cursor.fetchone()
                    if existing is not None:
                        if not self._same_capture(existing, normalized) or not self._same_items(cursor, normalized):
                            raise AcademicLiveSourceConflictError("capture_id_conflict")
                        status = "already_applied"
                    else:
                        data = normalized.request
                        cursor.execute(
                            f"""
                            INSERT INTO {_CAPTURE_TABLE} (
                              capture_row_id, capture_id, institution_id, board_id, academic_scope_id,
                              requested_url, effective_url, fetched_at, http_status, content_type, etag,
                              last_modified, body_bytes, body_length, body_sha256, parser_name, parser_version,
                              item_count, capture_manifest, capture_fingerprint, created_at
                            ) VALUES (
                              %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                              %s, %s, %s, %s, %s, now()
                            )
                            """,
                            (
                                normalized.capture_row_id, data.capture_id, data.institution_id, data.board_id,
                                data.academic_scope_id, data.requested_url, data.effective_url, data.fetched_at,
                                data.http_status, data.content_type, data.etag, data.last_modified, data.body_bytes,
                                -1, "0" * 64, data.parser_name, data.parser_version, len(normalized.items),
                                self._jsonb(normalized.capture_manifest), normalized.capture_fingerprint,
                            ),
                        )
                        self._inject("after_capture_insert")
                        for index, item in enumerate(normalized.items):
                            cursor.execute(
                                f"""
                                INSERT INTO {_ITEM_TABLE} (
                                  capture_item_id, capture_row_id, pst_sn, source_url, source_ordinal,
                                  source_record, record_fingerprint, created_at
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                                """,
                                (
                                    item["captureItemId"], normalized.capture_row_id, item["pstSn"],
                                    item["sourceUrl"], item["sourceOrdinal"], self._jsonb(item["sourceRecord"]),
                                    item["recordFingerprint"],
                                ),
                            )
                            if index == 0:
                                self._inject("after_first_item_insert")
                        self._inject("after_all_items_insert")
                        status = "committed"
                    self._assert_stored_integrity(cursor, normalized)
                    self._inject("before_commit")
            committed = True
            self._inject("after_commit")
            with connection.cursor() as cursor:
                self._assert_stored_integrity(cursor, normalized)
            return self._result(status, normalized)
        except AcademicLiveSourceInjectedFailure:
            if committed:
                raise AcademicLiveSourceAmbiguousCommitError("academic live-source database operation failed")
            raise
        except AcademicLiveSourceError:
            raise
        except Exception as exc:
            raise AcademicLiveSourceUnavailableError("academic live-source database operation failed") from exc
        finally:
            connection.close()

    def verify_capture(self, request: AcademicLiveSourceCaptureRequest) -> AcademicLiveSourceCaptureResult:
        """Read-only integrity verification for a requested immutable capture."""
        normalized = validate_academic_live_source_capture_request(request)
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                self._assert_stored_integrity(cursor, normalized)
            return self._result("already_applied", normalized)
        except AcademicLiveSourceError:
            raise
        except Exception as exc:
            raise AcademicLiveSourceUnavailableError("academic live-source database operation failed") from exc
        finally:
            connection.close()


__all__ = [
    "ACADEMIC_LIVE_SOURCE_MIGRATION_VERSION", "AcademicLiveSourceInjectedFailure",
    "PostgresAcademicLiveSourceStore",
]
