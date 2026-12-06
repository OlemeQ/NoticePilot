"""PostgreSQL implementation of the internal academic activation store.

This module is intentionally the sole product-database authority for the
academic runtime.  Node communicates with it only through the Python bridge.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from noticepilot_postgres_persistence import canonical_json_bytes, file_sha256

from .academic_companion_store import (
    AcademicActivationRequest,
    AcademicActivationResult,
    AcademicAmbiguousCommitError,
    AcademicConflictError,
    AcademicIntegrityError,
    AcademicNotFoundError,
    AcademicStoreUnavailableError,
    AcademicStoreValidationError,
    validate_academic_activation_request,
    validate_calendar_event_payload,
    validate_calendar_event_revision_payload,
)
from .persisted_academic_eligibility import evaluate_persisted_academic_eligibility


ACADEMIC_MIGRATION_VERSION = "0003_academic_companion_atomic_activation"
_ACTIVATION_TABLE = "noticepilot.academic_calendar_event_activation"
_HEAD_TABLE = "noticepilot.academic_calendar_event_head"
_FAILURE_POINTS = {
    "after_activation_insert",
    "after_head_write",
    "before_commit",
    "after_commit",
}


class AcademicInjectedFailure(RuntimeError):
    """Test-only error used to prove transaction boundaries."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _payload_equal(left: object, right: object) -> bool:
    return canonical_json_bytes(left) == canonical_json_bytes(right)


def _event_lock_key(calendar_event_id: str) -> int:
    digest = hashlib.sha256(calendar_event_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _ensure_event_id(calendar_event_id: object) -> str:
    from .academic_companion_store import _require_event_id  # local public-boundary helper

    return _require_event_id(calendar_event_id, "calendar event ID")


def _to_mapping(value: object, label: str) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        parsed = json.loads(value)
        if isinstance(parsed, Mapping):
            return parsed
    raise AcademicIntegrityError(f"stored {label} payload is invalid")


class PostgresAcademicCompanionStore:
    """Atomic, append-only activation store backed by PostgreSQL only."""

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
        if failure_point is not None and failure_point not in _FAILURE_POINTS:
            raise AcademicStoreValidationError("invalid test failure point")
        self.failure_point = failure_point
        self._connect_override = connect

    @property
    def migration_path(self) -> Path:
        return (
            self.foundation_root
            / "migrations"
            / "postgresql"
            / f"{ACADEMIC_MIGRATION_VERSION}.sql"
        )

    def _connect(self) -> Any:
        if not isinstance(self.database_url, str) or not self.database_url:
            raise AcademicStoreUnavailableError("academic database is unavailable")
        try:
            if self._connect_override is not None:
                connection = self._connect_override(self.database_url)
            else:
                import psycopg  # pylint: disable=import-outside-toplevel

                connection = psycopg.connect(
                    self.database_url,
                    connect_timeout=5,
                    application_name="noticepilot_academic_runtime_v01",
                )
            with connection.cursor() as cursor:
                cursor.execute("SET TIME ZONE 'UTC'")
            connection.commit()
            return connection
        except AcademicStoreUnavailableError:
            raise
        except Exception as exc:
            raise AcademicStoreUnavailableError("academic database is unavailable") from exc

    @staticmethod
    def _configure_transaction(cursor: Any) -> None:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cursor.execute("SET LOCAL statement_timeout = '10s'")
        cursor.execute("SET LOCAL lock_timeout = '3s'")
        cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")

    def _inject(self, point: str) -> None:
        if self.failure_point == point:
            raise AcademicInjectedFailure(point)

    @staticmethod
    def _jsonb(value: Mapping[str, object]) -> Any:
        from psycopg.types.json import Jsonb  # pylint: disable=import-outside-toplevel

        return Jsonb(dict(value))

    @staticmethod
    def _raise_database_error(error: Exception) -> None:
        # Drivers may include connection details or SQL in exception text. Never
        # allow that text to cross this persistence boundary.
        raise AcademicStoreUnavailableError("academic database operation failed") from error

    def _load_active_context_with_connection(
        self,
        connection: Any,
        calendar_event_id: str,
    ) -> Mapping[str, object]:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT
                  h.calendar_event_id,
                  h.active_revision_id,
                  h.head_generation,
                  a.calendar_event_id,
                  a.revision_id,
                  a.head_generation,
                  a.event_payload,
                  a.revision_payload,
                  a.authority_payload,
                  a.event_digest,
                  a.revision_digest,
                  a.authority_digest,
                  encode(sha256(convert_to(a.event_payload::text, 'UTF8')), 'hex'),
                  encode(sha256(convert_to(a.revision_payload::text, 'UTF8')), 'hex'),
                  encode(sha256(convert_to(a.authority_payload::text, 'UTF8')), 'hex')
                FROM {_HEAD_TABLE} AS h
                JOIN {_ACTIVATION_TABLE} AS a
                  ON a.calendar_event_id = h.calendar_event_id
                 AND a.revision_id = h.active_revision_id
                WHERE h.calendar_event_id = %s
                """,
                (calendar_event_id,),
            )
            row = cursor.fetchone()
        if row is None:
            raise AcademicNotFoundError("academic event is not found")
        (
            head_event_id,
            head_revision_id,
            head_generation,
            activation_event_id,
            activation_revision_id,
            activation_generation,
            event_payload,
            revision_payload,
            authority_payload,
            event_digest,
            revision_digest,
            authority_digest,
            event_recomputed,
            revision_recomputed,
            authority_recomputed,
        ) = row
        if (
            head_event_id != calendar_event_id
            or activation_event_id != calendar_event_id
            or head_revision_id != activation_revision_id
            or head_generation != activation_generation
            or event_digest != event_recomputed
            or revision_digest != revision_recomputed
            or authority_digest != authority_recomputed
        ):
            raise AcademicIntegrityError("persisted academic context integrity failed")

        event = _to_mapping(event_payload, "event")
        revision = _to_mapping(revision_payload, "revision")
        authority = _to_mapping(authority_payload, "authority")
        try:
            validate_calendar_event_payload(event)
            validate_calendar_event_revision_payload(revision)
            from runtime.academic_revision_authority_adapter import (
                validate_academic_calendar_revision_authority,
            )

            validate_academic_calendar_revision_authority(authority)
        except Exception as exc:
            raise AcademicIntegrityError("persisted academic context is invalid") from exc
        if (
            event.get("calendarEventId") != calendar_event_id
            or event.get("activeRevisionId") != head_revision_id
            or revision.get("calendarEventId") != calendar_event_id
            or revision.get("revisionId") != head_revision_id
            or authority.get("calendarEventId") != calendar_event_id
            or authority.get("calendarEventRevisionId") != head_revision_id
        ):
            raise AcademicIntegrityError("persisted academic context relationships failed")
        return {
            "calendarEvent": dict(event),
            "revisions": [dict(revision)],
            "authorityRecords": [dict(authority)],
            "headGeneration": int(head_generation),
        }

    def load_active_context(self, calendar_event_id: str) -> Mapping[str, object]:
        event_id = _ensure_event_id(calendar_event_id)
        connection = self._connect()
        try:
            return self._load_active_context_with_connection(connection, event_id)
        except (AcademicIntegrityError, AcademicNotFoundError, AcademicStoreValidationError):
            raise
        except Exception as exc:
            self._raise_database_error(exc)
        finally:
            connection.close()

    def _activation_result(
        self,
        *,
        status: str,
        calendar_event_id: str,
        active_revision_id: str,
        head_generation: int,
    ) -> AcademicActivationResult:
        context = self.load_active_context(calendar_event_id)
        decision = evaluate_persisted_academic_eligibility(context)
        return AcademicActivationResult(
            status=status,
            calendar_event_id=calendar_event_id,
            active_revision_id=active_revision_id,
            head_generation=head_generation,
            eligibility_decision=dict(decision),
        )

    def activate(self, request: AcademicActivationRequest) -> AcademicActivationResult:
        validate_academic_activation_request(request)
        event = request.calendar_event
        revision = request.revision
        authority = request.authority
        event_id = str(event["calendarEventId"])
        revision_id = str(revision["revisionId"])
        connection = self._connect()
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure_transaction(cursor)
                    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_event_lock_key(event_id),))
                    cursor.execute(
                        f"""
                        SELECT event_payload, revision_payload, authority_payload,
                               event_digest, revision_digest, authority_digest,
                               event_digest = encode(sha256(convert_to(event_payload::text, 'UTF8')), 'hex'),
                               revision_digest = encode(sha256(convert_to(revision_payload::text, 'UTF8')), 'hex'),
                               authority_digest = encode(sha256(convert_to(authority_payload::text, 'UTF8')), 'hex')
                        FROM {_ACTIVATION_TABLE}
                        WHERE revision_id = %s
                        """,
                        (revision_id,),
                    )
                    existing = cursor.fetchone()
                    cursor.execute(
                        f"""
                        SELECT active_revision_id, head_generation
                        FROM {_HEAD_TABLE}
                        WHERE calendar_event_id = %s
                        FOR UPDATE
                        """,
                        (event_id,),
                    )
                    current_head = cursor.fetchone()

                    if existing is not None:
                        (
                            stored_event,
                            stored_revision,
                            stored_authority,
                            _event_digest,
                            _revision_digest,
                            _authority_digest,
                            event_digest_bound,
                            revision_digest_bound,
                            authority_digest_bound,
                        ) = existing
                        same_payload = (
                            event_digest_bound
                            and revision_digest_bound
                            and authority_digest_bound
                            and _payload_equal(_to_mapping(stored_event, "event"), event)
                            and _payload_equal(_to_mapping(stored_revision, "revision"), revision)
                            and _payload_equal(_to_mapping(stored_authority, "authority"), authority)
                        )
                        if (
                            same_payload
                            and current_head is not None
                            and current_head[0] == revision_id
                        ):
                            status = "already_active"
                            generation = int(current_head[1])
                        else:
                            raise AcademicConflictError("revision_identity_collision")
                    else:
                        expected_revision = request.expected_active_revision_id
                        expected_generation = request.expected_head_generation
                        if current_head is None:
                            if expected_revision is not None or expected_generation is not None:
                                raise AcademicConflictError("stale_head")
                            generation = 1
                            status = "created"
                        else:
                            active_revision_id, current_generation = current_head
                            if (
                                expected_revision != active_revision_id
                                or expected_generation != current_generation
                            ):
                                raise AcademicConflictError("stale_head")
                            generation = int(current_generation) + 1
                            status = "activated"

                        cursor.execute(
                            f"""
                            INSERT INTO {_ACTIVATION_TABLE} (
                              revision_id, calendar_event_id, previous_revision_id,
                              head_generation, event_payload, revision_payload,
                              authority_payload, recorded_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                revision_id,
                                event_id,
                                revision.get("previousRevisionId"),
                                generation,
                                self._jsonb(event),
                                self._jsonb(revision),
                                self._jsonb(authority),
                                revision.get("recordedAt"),
                            ),
                        )
                        self._inject("after_activation_insert")
                        if current_head is None:
                            cursor.execute(
                                f"""
                                INSERT INTO {_HEAD_TABLE} (
                                  calendar_event_id, active_revision_id, head_generation, updated_at
                                ) VALUES (%s, %s, %s, %s)
                                """,
                                (event_id, revision_id, generation, _utc_now()),
                            )
                        else:
                            cursor.execute(
                                f"""
                                UPDATE {_HEAD_TABLE}
                                SET active_revision_id = %s,
                                    head_generation = %s,
                                    updated_at = %s
                                WHERE calendar_event_id = %s
                                  AND active_revision_id = %s
                                  AND head_generation = %s
                                """,
                                (
                                    revision_id,
                                    generation,
                                    _utc_now(),
                                    event_id,
                                    request.expected_active_revision_id,
                                    request.expected_head_generation,
                                ),
                            )
                            if cursor.rowcount != 1:
                                raise AcademicConflictError("stale_head")
                        self._inject("after_head_write")
                        cursor.execute(
                            f"""
                            SELECT 1
                            FROM {_HEAD_TABLE} AS h
                            JOIN {_ACTIVATION_TABLE} AS a
                              ON a.calendar_event_id = h.calendar_event_id
                             AND a.revision_id = h.active_revision_id
                             AND a.head_generation = h.head_generation
                            WHERE h.calendar_event_id = %s
                            """,
                            (event_id,),
                        )
                        if cursor.fetchone() is None:
                            raise AcademicIntegrityError("activation transaction invariant failed")
                        self._inject("before_commit")
            if self.failure_point == "after_commit":
                raise AcademicAmbiguousCommitError("academic activation outcome is ambiguous")
            return self._activation_result(
                status=status,
                calendar_event_id=event_id,
                active_revision_id=revision_id,
                head_generation=generation,
            )
        except (
            AcademicAmbiguousCommitError,
            AcademicConflictError,
            AcademicInjectedFailure,
            AcademicIntegrityError,
            AcademicStoreValidationError,
        ):
            raise
        except Exception as exc:
            self._raise_database_error(exc)
        finally:
            connection.close()

    def list_revision_history(self, calendar_event_id: str) -> list[Mapping[str, object]]:
        event_id = _ensure_event_id(calendar_event_id)
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    SELECT revision_id, previous_revision_id, head_generation, revision_payload
                    FROM {_ACTIVATION_TABLE}
                    WHERE calendar_event_id = %s
                    ORDER BY head_generation ASC
                    """,
                    (event_id,),
                )
                rows = cursor.fetchall()
            return [
                {
                    "revisionId": row[0],
                    "previousRevisionId": row[1],
                    "headGeneration": int(row[2]),
                    "revision": dict(_to_mapping(row[3], "revision")),
                }
                for row in rows
            ]
        except AcademicStoreValidationError:
            raise
        except Exception as exc:
            self._raise_database_error(exc)
        finally:
            connection.close()

    def verify_integrity(self) -> None:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SELECT calendar_event_id FROM {_HEAD_TABLE}")
                event_ids = [str(row[0]) for row in cursor.fetchall()]
            for event_id in event_ids:
                self._load_active_context_with_connection(connection, event_id)
        except AcademicIntegrityError:
            raise
        except Exception as exc:
            self._raise_database_error(exc)
        finally:
            connection.close()

    def readiness(self) -> bool:
        """Return only availability; detailed DB failures stay inside Python."""
        connection = None
        try:
            if not self.migration_path.is_file():
                return False
            checksum = file_sha256(self.migration_path)
            connection = self._connect()
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT checksum_sha256 FROM noticepilot.schema_migration WHERE version = %s",
                    (ACADEMIC_MIGRATION_VERSION,),
                )
                row = cursor.fetchone()
                if row is None or str(row[0]).strip() != checksum:
                    return False
                cursor.execute(
                    "SELECT to_regclass(%s), to_regclass(%s)",
                    (_ACTIVATION_TABLE, _HEAD_TABLE),
                )
                tables = cursor.fetchone()
                if not tables or not all(tables):
                    return False
            self.verify_integrity()
            return True
        except Exception:
            return False
        finally:
            if connection is not None:
                connection.close()
