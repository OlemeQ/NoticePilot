"""PostgreSQL store for immutable parent authority and resolution bindings."""
from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Callable, Mapping

from noticepilot_postgres_persistence import canonical_json_bytes, canonical_sha256

from .academic_parent_authority_store import (
    AcademicAuthorityBindingRequest,
    AcademicAuthorityBindingResult,
    AcademicParentAuthorityAmbiguousCommitError,
    AcademicParentAuthorityConflictError,
    AcademicParentAuthorityError,
    AcademicParentAuthorityIntegrityError,
    AcademicParentAuthoritySeedResult,
    AcademicParentAuthorityUnavailableError,
    AcademicParentAuthorityValidationError,
    NormalizedAcademicAuthorityBinding,
    NormalizedAcademicParentAuthority,
    PersistedAcademicLiveSourceCaptureItem,
    academic_authority_binding_id,
    academic_authority_binding_fingerprint,
    normalize_academic_authority_binding,
    normalize_academic_parent_authority,
    validate_academic_authority_binding_capture_item,
)


ACADEMIC_PARENT_AUTHORITY_MIGRATION_VERSION = "0007_academic_parent_authority_resolution"
_DOCUMENT_TABLE = "noticepilot.academic_parent_document"
_ROW_TABLE = "noticepilot.academic_parent_schedule_row"
_BINDING_TABLE = "noticepilot.academic_live_source_authority_binding"
_CAPTURE_TABLE = "noticepilot.academic_live_source_capture"
_CAPTURE_ITEM_TABLE = "noticepilot.academic_live_source_capture_item"
_FAILURE_POINTS = frozenset({
    "after_parent_document_insert",
    "after_first_parent_row_insert",
    "after_binding_insert",
    "before_commit",
    "after_commit",
})
_CAPTURE_ROW_ID_RE = re.compile(r"^acclivecap_[0-9a-f]{32}$")
_BINDING_ID_RE = re.compile(r"^acadauthbind_[0-9a-f]{32}$")


class AcademicParentAuthorityInjectedFailure(AcademicParentAuthorityError):
    """Test-only failure used to prove transaction and ambiguity behavior."""


def _as_mapping(value: object, label: str) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise AcademicParentAuthorityIntegrityError(f"stored {label} is invalid") from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise AcademicParentAuthorityIntegrityError(f"stored {label} is invalid")


def _as_string_tuple(value: object, label: str) -> tuple[str, ...]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise AcademicParentAuthorityIntegrityError(f"stored {label} is invalid") from exc
    if (
        not isinstance(value, (list, tuple))
        or any(not isinstance(item, str) for item in value)
    ):
        raise AcademicParentAuthorityIntegrityError(f"stored {label} is invalid")
    return tuple(value)


def _date_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError as exc:
        raise AcademicParentAuthorityIntegrityError("stored operational date is invalid") from exc


class PostgresAcademicParentAuthorityStore:
    """Append-only Q3 store with no activation, event, feed, or operator calls."""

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
            raise AcademicParentAuthorityValidationError("invalid test failure point")
        self.failure_point = failure_point
        self._connect_override = connect

    @property
    def migration_path(self) -> Path:
        return (
            self.foundation_root
            / "migrations"
            / "postgresql"
            / f"{ACADEMIC_PARENT_AUTHORITY_MIGRATION_VERSION}.sql"
        )

    def _connect(self) -> Any:
        if not isinstance(self.database_url, str) or not self.database_url:
            raise AcademicParentAuthorityUnavailableError(
                "academic parent authority database operation failed"
            )
        try:
            if self._connect_override is not None:
                connection = self._connect_override(self.database_url)
            else:
                import psycopg  # type: ignore

                connection = psycopg.connect(
                    self.database_url,
                    connect_timeout=5,
                    application_name="noticepilot_academic_parent_authority_v01",
                )
            with connection.cursor() as cursor:
                cursor.execute("SET TIME ZONE 'UTC'")
            connection.commit()
            return connection
        except AcademicParentAuthorityError:
            raise
        except Exception as exc:
            raise AcademicParentAuthorityUnavailableError(
                "academic parent authority database operation failed"
            ) from exc

    @staticmethod
    def _configure_transaction(cursor: Any) -> None:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cursor.execute("SET LOCAL statement_timeout = '10s'")
        cursor.execute("SET LOCAL lock_timeout = '3s'")
        cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")

    @staticmethod
    def _jsonb(value: object) -> Any:
        from psycopg.types.json import Jsonb  # type: ignore

        return Jsonb(value)

    def _inject(self, point: str) -> None:
        if self.failure_point == point:
            raise AcademicParentAuthorityInjectedFailure(point)

    @staticmethod
    def _same_document(
        row: tuple[Any, ...], normalized: NormalizedAcademicParentAuthority,
    ) -> bool:
        return (
            row[0] == normalized.institution_id
            and row[1] == normalized.academic_year
            and row[2] == normalized.title
            and row[3] == normalized.article_no
            and row[4] == normalized.attach_no
            and row[5] == normalized.official_download_url
            and row[6] == normalized.document_sha256
            and row[7] is normalized.contains_next_calendar_year_continuation
            and canonical_json_bytes(_as_mapping(row[8], "parent document payload"))
            == canonical_json_bytes(normalized.document_payload)
            and row[9] == normalized.document_fingerprint_sha256
        )

    @staticmethod
    def _same_parent_rows(
        cursor: Any, normalized: NormalizedAcademicParentAuthority,
    ) -> bool:
        cursor.execute(
            f"""
            SELECT parent_row_id, source_ordinal, source_text, normalized_title,
                   normalized_start, normalized_end, semantic_event_code,
                   academic_phase, term_evidence, scope_evidence, warning_codes,
                   row_payload, row_fingerprint_sha256
            FROM {_ROW_TABLE}
            WHERE parent_document_id = %s
            ORDER BY source_ordinal, parent_row_id
            """,
            (normalized.parent_document_id,),
        )
        rows = cursor.fetchall()
        if len(rows) != len(normalized.rows):
            return False
        expected_rows = sorted(
            normalized.rows,
            key=lambda item: (int(item["sourceOrdinal"]), str(item["parentRowId"])),
        )
        for stored, expected in zip(rows, expected_rows, strict=True):
            if (
                stored[0] != expected["parentRowId"]
                or stored[1] != expected["sourceOrdinal"]
                or stored[2] != expected["sourceText"]
                or stored[3] != expected["normalizedTitle"]
                or _date_text(stored[4]) != expected["normalizedStart"]
                or _date_text(stored[5]) != expected["normalizedEnd"]
                or stored[6] != expected["semanticEventCode"]
                or stored[7] != expected["academicPhase"]
                or _as_string_tuple(stored[8], "term evidence")
                != tuple(expected["termEvidence"])
                or stored[9] != expected["scopeEvidence"]
                or _as_string_tuple(stored[10], "warning codes")
                != tuple(expected["warningCodes"])
                or canonical_json_bytes(_as_mapping(stored[11], "parent row payload"))
                != canonical_json_bytes(expected)
                or stored[12] != expected["rowFingerprintSha256"]
            ):
                return False
        return True

    def _assert_parent_integrity(
        self, cursor: Any, normalized: NormalizedAcademicParentAuthority,
    ) -> None:
        cursor.execute(
            f"""
            SELECT institution_id, academic_year, title, article_no, attach_no,
                   official_download_url, document_sha256,
                   contains_next_calendar_year_continuation, document_payload,
                   document_fingerprint_sha256
            FROM {_DOCUMENT_TABLE}
            WHERE parent_document_id = %s
            """,
            (normalized.parent_document_id,),
        )
        row = cursor.fetchone()
        if (
            row is None
            or not self._same_document(row, normalized)
            or not self._same_parent_rows(cursor, normalized)
            or canonical_sha256(normalized.document_payload)
            != normalized.document_fingerprint_sha256
        ):
            raise AcademicParentAuthorityIntegrityError("stored parent authority integrity failed")

    @staticmethod
    def _seed_result(
        status: str, normalized: NormalizedAcademicParentAuthority,
    ) -> AcademicParentAuthoritySeedResult:
        return AcademicParentAuthoritySeedResult(
            status=status,
            parent_document_id=normalized.parent_document_id,
            academic_year=normalized.academic_year,
            row_count=len(normalized.rows),
            document_sha256=normalized.document_sha256,
            document_fingerprint_sha256=normalized.document_fingerprint_sha256,
        )

    def seed_parent_authority(
        self, parent_schedule: Mapping[str, object],
    ) -> AcademicParentAuthoritySeedResult:
        normalized = normalize_academic_parent_authority(parent_schedule)
        connection = self._connect()
        committed = False
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure_transaction(cursor)
                    lock_key = (
                        f"noticepilot:academic-parent-authority:"
                        f"{normalized.institution_id}:{normalized.parent_document_id}"
                    )
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (lock_key,),
                    )
                    cursor.execute(
                        f"""
                        SELECT institution_id, academic_year, title, article_no, attach_no,
                               official_download_url, document_sha256,
                               contains_next_calendar_year_continuation, document_payload,
                               document_fingerprint_sha256
                        FROM {_DOCUMENT_TABLE}
                        WHERE parent_document_id = %s
                        FOR UPDATE
                        """,
                        (normalized.parent_document_id,),
                    )
                    existing = cursor.fetchone()
                    if existing is not None:
                        if (
                            not self._same_document(existing, normalized)
                            or not self._same_parent_rows(cursor, normalized)
                        ):
                            raise AcademicParentAuthorityConflictError(
                                "parent_authority_identity_conflict"
                            )
                        status = "already_applied"
                    else:
                        cursor.execute(
                            f"""
                            INSERT INTO {_DOCUMENT_TABLE} (
                              parent_document_id, institution_id, academic_year, title,
                              article_no, attach_no, official_download_url, document_sha256,
                              contains_next_calendar_year_continuation, document_payload,
                              document_fingerprint_sha256, recorded_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                            """,
                            (
                                normalized.parent_document_id,
                                normalized.institution_id,
                                normalized.academic_year,
                                normalized.title,
                                normalized.article_no,
                                normalized.attach_no,
                                normalized.official_download_url,
                                normalized.document_sha256,
                                normalized.contains_next_calendar_year_continuation,
                                self._jsonb(normalized.document_payload),
                                normalized.document_fingerprint_sha256,
                            ),
                        )
                        self._inject("after_parent_document_insert")
                        for index, row in enumerate(normalized.rows):
                            cursor.execute(
                                f"""
                                INSERT INTO {_ROW_TABLE} (
                                  parent_row_id, parent_document_id, source_ordinal,
                                  source_text, normalized_title, normalized_start,
                                  normalized_end, semantic_event_code, academic_phase,
                                  term_evidence, scope_evidence, warning_codes, row_payload,
                                  row_fingerprint_sha256, recorded_at
                                ) VALUES (
                                  %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                  %s, %s, %s, now()
                                )
                                """,
                                (
                                    row["parentRowId"],
                                    normalized.parent_document_id,
                                    row["sourceOrdinal"],
                                    row["sourceText"],
                                    row["normalizedTitle"],
                                    row["normalizedStart"],
                                    row["normalizedEnd"],
                                    row["semanticEventCode"],
                                    row["academicPhase"],
                                    self._jsonb(row["termEvidence"]),
                                    row["scopeEvidence"],
                                    self._jsonb(row["warningCodes"]),
                                    self._jsonb(row),
                                    row["rowFingerprintSha256"],
                                ),
                            )
                            if index == 0:
                                self._inject("after_first_parent_row_insert")
                        status = "committed"
                    self._assert_parent_integrity(cursor, normalized)
                    self._inject("before_commit")
            committed = True
            self._inject("after_commit")
            with connection.cursor() as cursor:
                self._assert_parent_integrity(cursor, normalized)
            return self._seed_result(status, normalized)
        except AcademicParentAuthorityInjectedFailure:
            if committed:
                raise AcademicParentAuthorityAmbiguousCommitError(
                    "academic parent authority database operation failed"
                )
            raise
        except AcademicParentAuthorityError:
            raise
        except Exception as exc:
            raise AcademicParentAuthorityUnavailableError(
                "academic parent authority database operation failed"
            ) from exc
        finally:
            connection.close()

    @staticmethod
    def _capture_item_from_row(row: tuple[Any, ...]) -> PersistedAcademicLiveSourceCaptureItem:
        source_record = _as_mapping(row[8], "capture source record")
        if (
            row[2] != "kangwon.ac.kr"
            or row[3] not in {"714", "873"}
            or row[4] != {"714": "chuncheon_samcheok", "873": "gangneung_wonju"}[row[3]]
            or canonical_sha256(source_record) != row[9]
        ):
            raise AcademicParentAuthorityIntegrityError("stored capture item integrity failed")
        return PersistedAcademicLiveSourceCaptureItem(
            capture_item_id=row[0],
            capture_row_id=row[1],
            institution_id=row[2],
            board_id=row[3],
            academic_scope_id=row[4],
            pst_sn=row[5],
            source_url=row[6],
            source_ordinal=row[7],
            source_record=dict(source_record),
            record_fingerprint=row[9],
        )

    def _read_capture_items(
        self, cursor: Any, capture_row_id: str,
    ) -> tuple[PersistedAcademicLiveSourceCaptureItem, ...]:
        cursor.execute(
            f"""
            SELECT item.capture_item_id, item.capture_row_id, capture.institution_id,
                   capture.board_id, capture.academic_scope_id, item.pst_sn,
                   item.source_url, item.source_ordinal, item.source_record,
                   item.record_fingerprint
            FROM {_CAPTURE_ITEM_TABLE} AS item
            JOIN {_CAPTURE_TABLE} AS capture
              ON capture.capture_row_id = item.capture_row_id
            WHERE item.capture_row_id = %s
            ORDER BY item.source_ordinal, item.pst_sn
            """,
            (capture_row_id,),
        )
        return tuple(self._capture_item_from_row(row) for row in cursor.fetchall())

    def read_capture_items(
        self, capture_row_id: str,
    ) -> tuple[PersistedAcademicLiveSourceCaptureItem, ...]:
        if not isinstance(capture_row_id, str) or not _CAPTURE_ROW_ID_RE.fullmatch(capture_row_id):
            raise AcademicParentAuthorityValidationError("invalid capture_row_id")
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                return self._read_capture_items(cursor, capture_row_id)
        except AcademicParentAuthorityError:
            raise
        except Exception as exc:
            raise AcademicParentAuthorityUnavailableError(
                "academic parent authority database operation failed"
            ) from exc
        finally:
            connection.close()

    @staticmethod
    def _binding_from_row(row: tuple[Any, ...]) -> NormalizedAcademicAuthorityBinding:
        binding = NormalizedAcademicAuthorityBinding(
            binding_id=row[0],
            capture_item_id=row[1],
            parent_document_id=row[2],
            parent_row_id=row[3],
            resolution_status=row[4],
            academic_year=row[5],
            academic_scope_id=row[6],
            primary_term=row[7],
            occurrence_term=row[8],
            occurrence_season=row[9],
            term_memberships=_as_string_tuple(row[10], "term memberships"),
            subscription_bundle=row[11],
            operational_title=row[12],
            operational_start=_date_text(row[13]),
            operational_end=_date_text(row[14]),
            resolution_review_state=row[15],
            auto_activation_eligible=row[16],
            source_publication_status=row[17],
            representative_url=row[18],
            matching_policy_version=row[19],
            term_policy_version=row[20],
            warning_codes=_as_string_tuple(row[21], "warning codes"),
            evidence=dict(_as_mapping(row[22], "binding evidence")),
            binding_fingerprint_sha256=row[23],
        )
        if (
            not _BINDING_ID_RE.fullmatch(binding.binding_id)
            or binding.binding_id != academic_authority_binding_id(
                capture_item_id=binding.capture_item_id,
                parent_document_id=binding.parent_document_id,
                matching_policy_version=binding.matching_policy_version,
                term_policy_version=binding.term_policy_version,
            )
            or academic_authority_binding_fingerprint(binding)
            != binding.binding_fingerprint_sha256
        ):
            raise AcademicParentAuthorityIntegrityError("stored authority binding integrity failed")
        return binding

    @staticmethod
    def _select_binding(cursor: Any, *, where: str, values: tuple[object, ...]) -> None:
        cursor.execute(
            f"""
            SELECT binding_id, capture_item_id, parent_document_id, parent_row_id,
                   resolution_status, academic_year, academic_scope_id, primary_term,
                   occurrence_term, occurrence_season, term_memberships,
                   subscription_bundle, operational_title, operational_start,
                   operational_end, resolution_review_state, auto_activation_eligible,
                   source_publication_status, representative_url,
                   matching_policy_version, term_policy_version, warning_codes,
                   evidence, binding_fingerprint_sha256
            FROM {_BINDING_TABLE}
            WHERE {where}
            """,
            values,
        )

    def _read_binding(
        self, cursor: Any, binding_id: str,
    ) -> NormalizedAcademicAuthorityBinding | None:
        self._select_binding(cursor, where="binding_id = %s", values=(binding_id,))
        row = cursor.fetchone()
        return None if row is None else self._binding_from_row(row)

    def read_binding(self, binding_id: str) -> NormalizedAcademicAuthorityBinding:
        if not isinstance(binding_id, str) or not _BINDING_ID_RE.fullmatch(binding_id):
            raise AcademicParentAuthorityValidationError("invalid binding_id")
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                binding = self._read_binding(cursor, binding_id)
            if binding is None:
                raise AcademicParentAuthorityIntegrityError("stored authority binding is missing")
            return binding
        except AcademicParentAuthorityError:
            raise
        except Exception as exc:
            raise AcademicParentAuthorityUnavailableError(
                "academic parent authority database operation failed"
            ) from exc
        finally:
            connection.close()

    @staticmethod
    def _binding_result(
        status: str, binding: NormalizedAcademicAuthorityBinding,
    ) -> AcademicAuthorityBindingResult:
        return AcademicAuthorityBindingResult(
            status=status,
            binding_id=binding.binding_id,
            capture_item_id=binding.capture_item_id,
            parent_document_id=binding.parent_document_id,
            binding_fingerprint_sha256=binding.binding_fingerprint_sha256,
        )

    def persist_binding(
        self, request: AcademicAuthorityBindingRequest,
    ) -> AcademicAuthorityBindingResult:
        normalized = normalize_academic_authority_binding(request)
        connection = self._connect()
        committed = False
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure_transaction(cursor)
                    lock_key = (
                        f"noticepilot:academic-authority-binding:"
                        f"{normalized.capture_item_id}:{normalized.parent_document_id}:"
                        f"{normalized.matching_policy_version}:{normalized.term_policy_version}"
                    )
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (lock_key,),
                    )
                    cursor.execute(
                        f"""
                        SELECT item.capture_item_id, item.capture_row_id,
                               capture.institution_id, capture.board_id,
                               capture.academic_scope_id, item.pst_sn, item.source_url,
                               item.source_ordinal, item.source_record,
                               item.record_fingerprint
                        FROM {_CAPTURE_ITEM_TABLE} AS item
                        JOIN {_CAPTURE_TABLE} AS capture
                          ON capture.capture_row_id = item.capture_row_id
                        WHERE item.capture_item_id = %s
                        """,
                        (normalized.capture_item_id,),
                    )
                    item_row = cursor.fetchone()
                    if item_row is None:
                        raise AcademicParentAuthorityIntegrityError(
                            "persisted capture item is missing"
                        )
                    item = self._capture_item_from_row(item_row)
                    try:
                        validate_academic_authority_binding_capture_item(
                            normalized, item,
                        )
                    except AcademicParentAuthorityValidationError as exc:
                        raise AcademicParentAuthorityIntegrityError(
                            "capture evidence does not match persisted item"
                        ) from exc
                    cursor.execute(
                        f"""
                        SELECT document_payload, academic_year
                        FROM {_DOCUMENT_TABLE}
                        WHERE parent_document_id = %s
                        """,
                        (normalized.parent_document_id,),
                    )
                    document = cursor.fetchone()
                    parent_row = None
                    if normalized.parent_row_id is not None:
                        cursor.execute(
                            f"""
                            SELECT row_payload
                            FROM {_ROW_TABLE}
                            WHERE parent_document_id = %s AND parent_row_id = %s
                            """,
                            (normalized.parent_document_id, normalized.parent_row_id),
                        )
                        parent_row = cursor.fetchone()
                    selected_parent_invalid = (
                        normalized.parent_row_id is not None
                        and (
                            parent_row is None
                            or document is None
                            or document[1] != normalized.academic_year
                            or canonical_json_bytes(
                                _as_mapping(document[0], "parent document payload")
                            )
                            != canonical_json_bytes(
                                _as_mapping(
                                    normalized.evidence.get("parentDocument"),
                                    "parent document evidence",
                                )
                            )
                            or canonical_json_bytes(
                                _as_mapping(parent_row[0], "parent row payload")
                            )
                            != canonical_json_bytes(
                                _as_mapping(
                                    normalized.evidence.get("parentRow"),
                                    "parent row evidence",
                                )
                            )
                        )
                    )
                    if document is None or selected_parent_invalid:
                        raise AcademicParentAuthorityIntegrityError(
                            "binding evidence does not match persisted parent authority"
                        )
                    self._select_binding(
                        cursor,
                        where=(
                            "capture_item_id = %s AND parent_document_id = %s "
                            "AND matching_policy_version = %s AND term_policy_version = %s "
                            "FOR UPDATE"
                        ),
                        values=(
                            normalized.capture_item_id,
                            normalized.parent_document_id,
                            normalized.matching_policy_version,
                            normalized.term_policy_version,
                        ),
                    )
                    existing_row = cursor.fetchone()
                    if existing_row is not None:
                        existing = self._binding_from_row(existing_row)
                        if existing != normalized:
                            raise AcademicParentAuthorityConflictError(
                                "authority_binding_identity_conflict"
                            )
                        status = "already_applied"
                    else:
                        cursor.execute(
                            f"""
                            INSERT INTO {_BINDING_TABLE} (
                              binding_id, capture_item_id, parent_document_id,
                              parent_row_id, resolution_status, academic_year,
                              academic_scope_id, primary_term, occurrence_term,
                              occurrence_season, term_memberships,
                              subscription_bundle, operational_title,
                              operational_start, operational_end,
                              resolution_review_state, auto_activation_eligible,
                              source_publication_status, representative_url,
                              matching_policy_version, term_policy_version,
                              warning_codes, evidence,
                              binding_fingerprint_sha256, recorded_at
                            ) VALUES (
                              %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                              %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                              %s, %s, now()
                            )
                            """,
                            (
                                normalized.binding_id,
                                normalized.capture_item_id,
                                normalized.parent_document_id,
                                normalized.parent_row_id,
                                normalized.resolution_status,
                                normalized.academic_year,
                                normalized.academic_scope_id,
                                normalized.primary_term,
                                normalized.occurrence_term,
                                normalized.occurrence_season,
                                self._jsonb(list(normalized.term_memberships)),
                                normalized.subscription_bundle,
                                normalized.operational_title,
                                normalized.operational_start,
                                normalized.operational_end,
                                normalized.resolution_review_state,
                                normalized.auto_activation_eligible,
                                normalized.source_publication_status,
                                normalized.representative_url,
                                normalized.matching_policy_version,
                                normalized.term_policy_version,
                                self._jsonb(list(normalized.warning_codes)),
                                self._jsonb(dict(normalized.evidence)),
                                normalized.binding_fingerprint_sha256,
                            ),
                        )
                        self._inject("after_binding_insert")
                        status = "committed"
                    stored = self._read_binding(cursor, normalized.binding_id)
                    if stored != normalized:
                        raise AcademicParentAuthorityIntegrityError(
                            "stored authority binding integrity failed"
                        )
                    self._inject("before_commit")
            committed = True
            self._inject("after_commit")
            with connection.cursor() as cursor:
                stored = self._read_binding(cursor, normalized.binding_id)
            if stored != normalized:
                raise AcademicParentAuthorityIntegrityError(
                    "stored authority binding integrity failed"
                )
            return self._binding_result(status, normalized)
        except AcademicParentAuthorityInjectedFailure:
            if committed:
                raise AcademicParentAuthorityAmbiguousCommitError(
                    "academic parent authority database operation failed"
                )
            raise
        except AcademicParentAuthorityError:
            raise
        except Exception as exc:
            raise AcademicParentAuthorityUnavailableError(
                "academic parent authority database operation failed"
            ) from exc
        finally:
            connection.close()


__all__ = [
    "ACADEMIC_PARENT_AUTHORITY_MIGRATION_VERSION",
    "AcademicParentAuthorityInjectedFailure",
    "PostgresAcademicParentAuthorityStore",
]
