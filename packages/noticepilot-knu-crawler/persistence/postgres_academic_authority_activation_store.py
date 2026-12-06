"""PostgreSQL QRS provenance store layered around the 0003 activation boundary."""
from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import Path
from typing import Any, Callable, Mapping

from noticepilot_postgres_persistence import canonical_json_bytes, canonical_sha256

from .academic_authority_activation_store import (
    AcademicAuthorityActivationCandidate,
    AcademicAuthorityActivationConflictError,
    AcademicAuthorityActivationError,
    AcademicAuthorityActivationIntegrityError,
    AcademicAuthorityActivationReceipt,
    AcademicAuthorityActivationUnavailableError,
    AcademicAuthorityActivationValidationError,
    AcademicAuthorityEventIdentity,
    AcademicAuthorityHistoricalActivation,
    AcademicAuthorityReceiptRequest,
    AcademicAuthoritySourceLink,
    event_identity_key,
    validate_approved_candidate,
    validate_binding_id,
    validate_receipt_request,
)
from .postgres_academic_parent_authority_store import PostgresAcademicParentAuthorityStore
from .academic_companion_store import (
    validate_calendar_event_payload,
    validate_calendar_event_revision_payload,
)
from runtime.academic_revision_authority_adapter import (
    validate_academic_calendar_revision_authority,
)


ACADEMIC_AUTHORITY_ACTIVATION_MIGRATION_VERSION = (
    "0008_academic_authority_activation_link"
)
_IDENTITY = "noticepilot.academic_authority_event_identity"
_SOURCE_LINK = "noticepilot.academic_authority_source_link"
_RECEIPT = "noticepilot.academic_authority_activation_receipt"
_FAILURE_POINTS = frozenset({"before_receipt_insert"})


class AcademicAuthorityActivationInjectedFailure(AcademicAuthorityActivationError):
    """Test-only failure that proves activation/receipt retry behavior."""


def _mapping(value: object, label: str) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError as exc:
            raise AcademicAuthorityActivationIntegrityError(
                f"stored {label} is invalid"
            ) from exc
        if isinstance(decoded, Mapping):
            return decoded
    raise AcademicAuthorityActivationIntegrityError(f"stored {label} is invalid")


def _same(left: object, right: object) -> bool:
    return canonical_json_bytes(left) == canonical_json_bytes(right)


class PostgresAcademicAuthorityActivationStore:
    def __init__(
        self,
        *,
        database_url: str | None = None,
        foundation_root: Path | None = None,
        failure_point: str | None = None,
        connect: Callable[..., Any] | None = None,
        opaque: Callable[[str], str] | None = None,
    ) -> None:
        self.database_url = database_url or os.environ.get(
            "NOTICEPILOT_ACADEMIC_DATABASE_URL"
        )
        self.foundation_root = foundation_root or Path(__file__).resolve().parents[1]
        if failure_point is not None and failure_point not in _FAILURE_POINTS:
            raise AcademicAuthorityActivationValidationError(
                "invalid test failure point"
            )
        self.failure_point = failure_point
        self._connect_override = connect
        self._opaque_override = opaque

    @property
    def migration_path(self) -> Path:
        return (
            self.foundation_root / "migrations" / "postgresql"
            / f"{ACADEMIC_AUTHORITY_ACTIVATION_MIGRATION_VERSION}.sql"
        )

    def _connect(self) -> Any:
        if not isinstance(self.database_url, str) or not self.database_url:
            raise AcademicAuthorityActivationUnavailableError(
                "academic authority activation database is unavailable"
            )
        try:
            if self._connect_override is not None:
                connection = self._connect_override(self.database_url)
            else:
                import psycopg  # pylint: disable=import-outside-toplevel
                connection = psycopg.connect(
                    self.database_url,
                    connect_timeout=5,
                    application_name="noticepilot_academic_authority_activation_v01",
                )
            with connection.cursor() as cursor:
                cursor.execute("SET TIME ZONE 'UTC'")
            connection.commit()
            return connection
        except AcademicAuthorityActivationError:
            raise
        except Exception as exc:
            raise AcademicAuthorityActivationUnavailableError(
                "academic authority activation database is unavailable"
            ) from exc

    @staticmethod
    def _configure(cursor: Any) -> None:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cursor.execute("SET LOCAL statement_timeout = '10s'")
        cursor.execute("SET LOCAL lock_timeout = '3s'")
        cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")

    @staticmethod
    def _jsonb(value: Mapping[str, object]) -> Any:
        from psycopg.types.json import Jsonb  # pylint: disable=import-outside-toplevel
        return Jsonb(dict(value))

    def _opaque(self, prefix: str) -> str:
        value = (
            self._opaque_override(prefix)
            if self._opaque_override is not None
            else f"{prefix}_{secrets.token_hex(16)}"
        )
        if not isinstance(value, str) or not re.fullmatch(
            rf"^{re.escape(prefix)}_[0-9a-f]{{32}}$", value
        ):
            raise AcademicAuthorityActivationValidationError("invalid opaque ID")
        return value

    def load_candidate(
        self, binding_id: str,
    ) -> AcademicAuthorityActivationCandidate:
        identifier = validate_binding_id(binding_id)
        # Q3's reader independently verifies the binding ID, fingerprint, and
        # strict stored payload before R1 reads its relational provenance.
        binding = PostgresAcademicParentAuthorityStore(
            database_url=self.database_url,
            foundation_root=self.foundation_root,
        ).read_binding(identifier)
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT d.institution_id, d.document_sha256,
                           c.board_id, c.academic_scope_id,
                           i.pst_sn, i.source_url, i.capture_item_id,
                           i.source_record, i.record_fingerprint,
                           r.parent_document_id, r.parent_row_id
                    FROM noticepilot.academic_live_source_authority_binding AS b
                    JOIN noticepilot.academic_live_source_capture_item AS i
                      ON i.capture_item_id = b.capture_item_id
                    JOIN noticepilot.academic_live_source_capture AS c
                      ON c.capture_row_id = i.capture_row_id
                    JOIN noticepilot.academic_parent_document AS d
                      ON d.parent_document_id = b.parent_document_id
                     AND d.academic_year = b.academic_year
                    JOIN noticepilot.academic_parent_schedule_row AS r
                      ON r.parent_document_id = b.parent_document_id
                     AND r.parent_row_id = b.parent_row_id
                    WHERE b.binding_id = %s
                    """,
                    (identifier,),
                )
                row = cursor.fetchone()
            if row is None:
                raise AcademicAuthorityActivationIntegrityError(
                    "approved binding provenance is missing"
                )
            (
                institution_id,
                document_sha256,
                board_id,
                capture_scope,
                pst_sn,
                observed_source_url,
                capture_item_id,
                source_record,
                record_fingerprint,
                parent_document_id,
                parent_row_id,
            ) = row
            if (
                capture_item_id != binding.capture_item_id
                or parent_document_id != binding.parent_document_id
                or parent_row_id != binding.parent_row_id
                or capture_scope != binding.academic_scope_id
            ):
                raise AcademicAuthorityActivationIntegrityError(
                    "approved binding provenance is inconsistent"
                )
            evidence = {
                "bindingFingerprintSha256": binding.binding_fingerprint_sha256,
                "captureRecordFingerprintSha256": record_fingerprint,
                "sourceRecord": dict(_mapping(source_record, "source record")),
            }
            candidate = AcademicAuthorityActivationCandidate(
                binding_id=binding.binding_id,
                binding_fingerprint_sha256=binding.binding_fingerprint_sha256,
                capture_item_id=binding.capture_item_id,
                parent_document_id=binding.parent_document_id,
                parent_row_id=str(binding.parent_row_id),
                institution_id=str(institution_id),
                academic_year=int(binding.academic_year),
                academic_scope_id=binding.academic_scope_id,
                primary_term=str(binding.primary_term),
                subscription_bundle=str(binding.subscription_bundle),
                operational_title=str(binding.operational_title),
                operational_start=str(binding.operational_start),
                operational_end=str(binding.operational_end),
                resolution_status=binding.resolution_status,
                resolution_review_state=binding.resolution_review_state,
                auto_activation_eligible=binding.auto_activation_eligible,
                source_publication_status=binding.source_publication_status,
                representative_url=str(binding.representative_url),
                board_id=str(board_id),
                pst_sn=str(pst_sn),
                observed_source_url=str(observed_source_url),
                document_sha256=str(document_sha256),
                evidence=evidence,
            )
            validate_approved_candidate(candidate)
            return candidate
        except AcademicAuthorityActivationError:
            raise
        except Exception as exc:
            raise AcademicAuthorityActivationUnavailableError(
                "academic authority activation database operation failed"
            ) from exc
        finally:
            connection.close()

    def prepare_activation(
        self, candidate: AcademicAuthorityActivationCandidate,
    ) -> tuple[AcademicAuthorityEventIdentity, AcademicAuthoritySourceLink]:
        validate_approved_candidate(candidate)
        identity_key = event_identity_key(candidate)
        identity_payload = {
            "institutionId": candidate.institution_id,
            "academicYear": candidate.academic_year,
            "parentRowId": candidate.parent_row_id,
            "academicScopeId": candidate.academic_scope_id,
        }
        identity_fingerprint = canonical_sha256(identity_payload)
        source_identity = (
            f"{candidate.institution_id}:{candidate.board_id}:{candidate.pst_sn}"
        )
        link_evidence = {
            "bindingId": candidate.binding_id,
            "bindingFingerprintSha256": candidate.binding_fingerprint_sha256,
            "captureItemId": candidate.capture_item_id,
            "sourceIdentityKey": source_identity,
            "observedSourceUrl": candidate.observed_source_url,
            "representativeUrl": candidate.representative_url,
            "sourcePublicationStatus": candidate.source_publication_status,
            "evidence": dict(candidate.evidence),
        }
        link_fingerprint = canonical_sha256(link_evidence)
        connection = self._connect()
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure(cursor)
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (f"noticepilot:qrs-event-identity:{identity_key}",),
                    )
                    cursor.execute(
                        f"""
                        SELECT calendar_event_id, identity_payload,
                               identity_fingerprint_sha256
                        FROM {_IDENTITY}
                        WHERE event_identity_key = %s
                        FOR UPDATE
                        """,
                        (identity_key,),
                    )
                    existing_identity = cursor.fetchone()
                    if existing_identity is None:
                        event_id = self._opaque("evt")
                        cursor.execute(
                            f"""
                            INSERT INTO {_IDENTITY} (
                              event_identity_key, institution_id, academic_year,
                              parent_row_id, academic_scope_id, calendar_event_id,
                              identity_payload, identity_fingerprint_sha256, issued_at
                            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,now())
                            """,
                            (
                                identity_key,
                                candidate.institution_id,
                                candidate.academic_year,
                                candidate.parent_row_id,
                                candidate.academic_scope_id,
                                event_id,
                                self._jsonb(identity_payload),
                                identity_fingerprint,
                            ),
                        )
                    else:
                        event_id = str(existing_identity[0])
                        if (
                            not _same(
                                _mapping(existing_identity[1], "event identity"),
                                identity_payload,
                            )
                            or existing_identity[2] != identity_fingerprint
                        ):
                            raise AcademicAuthorityActivationConflictError(
                                "event_identity_conflict"
                            )
                    cursor.execute(
                        f"""
                        SELECT source_link_id, event_identity_key,
                               calendar_event_id, source_identity_key,
                               evidence, link_fingerprint_sha256
                        FROM {_SOURCE_LINK}
                        WHERE binding_id = %s
                        FOR UPDATE
                        """,
                        (candidate.binding_id,),
                    )
                    existing_link = cursor.fetchone()
                    if existing_link is None:
                        source_link_id = self._opaque("evsrc")
                        cursor.execute(
                            f"""
                            INSERT INTO {_SOURCE_LINK} (
                              source_link_id, binding_id, event_identity_key,
                              calendar_event_id, capture_item_id,
                              source_identity_key, observed_source_url,
                              representative_url, source_publication_status,
                              evidence, link_fingerprint_sha256, recorded_at
                            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                            """,
                            (
                                source_link_id,
                                candidate.binding_id,
                                identity_key,
                                event_id,
                                candidate.capture_item_id,
                                source_identity,
                                candidate.observed_source_url,
                                candidate.representative_url,
                                candidate.source_publication_status,
                                self._jsonb(link_evidence),
                                link_fingerprint,
                            ),
                        )
                    else:
                        source_link_id = str(existing_link[0])
                        if (
                            existing_link[1] != identity_key
                            or existing_link[2] != event_id
                            or existing_link[3] != source_identity
                            or not _same(
                                _mapping(existing_link[4], "source link evidence"),
                                link_evidence,
                            )
                            or existing_link[5] != link_fingerprint
                        ):
                            raise AcademicAuthorityActivationConflictError(
                                "source_link_conflict"
                            )
            return (
                AcademicAuthorityEventIdentity(identity_key, event_id),
                AcademicAuthoritySourceLink(source_link_id, source_identity),
            )
        except AcademicAuthorityActivationError:
            raise
        except Exception as exc:
            raise AcademicAuthorityActivationUnavailableError(
                "academic authority activation database operation failed"
            ) from exc
        finally:
            connection.close()

    def find_binding_activation(
        self,
        candidate: AcademicAuthorityActivationCandidate,
        identity: AcademicAuthorityEventIdentity,
        source_link: AcademicAuthoritySourceLink,
        projection: Mapping[str, object],
    ) -> AcademicAuthorityHistoricalActivation | None:
        validate_approved_candidate(candidate)
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT a.revision_id, a.head_generation,
                           a.event_payload, a.revision_payload,
                           a.authority_payload,
                           a.event_digest =
                             encode(sha256(convert_to(a.event_payload::text, 'UTF8')), 'hex'),
                           a.revision_digest =
                             encode(sha256(convert_to(a.revision_payload::text, 'UTF8')), 'hex'),
                           a.authority_digest =
                             encode(sha256(convert_to(a.authority_payload::text, 'UTF8')), 'hex')
                    FROM noticepilot.academic_calendar_event_activation AS a
                    WHERE a.calendar_event_id = %s
                      AND a.event_payload->>'canonicalCandidateId' = %s
                      AND a.revision_payload->>'sourceCandidateId' = %s
                    ORDER BY a.head_generation
                    """,
                    (
                        identity.calendar_event_id,
                        candidate.binding_id,
                        candidate.binding_id,
                    ),
                )
                rows = cursor.fetchall()
            matches: list[AcademicAuthorityHistoricalActivation] = []
            for row in rows:
                event = _mapping(row[2], "historical event")
                revision = _mapping(row[3], "historical revision")
                authority = _mapping(row[4], "historical authority")
                kind = revision.get("kind")
                if (
                    row[5] is True
                    and row[6] is True
                    and row[7] is True
                    and event.get("calendarEventId") == identity.calendar_event_id
                    and event.get("activeRevisionId") == row[0]
                    and revision.get("revisionId") == row[0]
                    and revision.get("calendarEventId")
                    == identity.calendar_event_id
                    and authority.get("calendarEventId")
                    == identity.calendar_event_id
                    and authority.get("calendarEventRevisionId") == row[0]
                    and authority.get("representativeSourceLinkId")
                    == source_link.source_link_id
                    and _same(event.get("projection"), projection)
                    and _same(revision.get("projection"), projection)
                    and kind in {"created", "extension"}
                ):
                    matches.append(AcademicAuthorityHistoricalActivation(
                        active_revision_id=str(row[0]),
                        head_generation=int(row[1]),
                        activation_status=(
                            "created" if kind == "created" else "activated"
                        ),
                    ))
            if len(matches) > 1:
                raise AcademicAuthorityActivationIntegrityError(
                    "multiple binding activation histories are invalid"
                )
            return matches[0] if matches else None
        except AcademicAuthorityActivationError:
            raise
        except Exception as exc:
            raise AcademicAuthorityActivationUnavailableError(
                "academic authority activation database operation failed"
            ) from exc
        finally:
            connection.close()

    @staticmethod
    def _receipt_from_row(row: tuple[Any, ...]) -> AcademicAuthorityActivationReceipt:
        receipt = AcademicAuthorityActivationReceipt(
            receipt_id=str(row[0]),
            binding_id=str(row[1]),
            event_identity_key=str(row[2]),
            calendar_event_id=str(row[3]),
            source_link_id=str(row[4]),
            active_revision_id=str(row[5]),
            head_generation=int(row[6]),
            activation_status=str(row[7]),
            projection_fingerprint_sha256=str(row[8]),
        )
        payload = _mapping(row[9], "activation receipt")
        if (
            receipt.receipt_id
            != f"acadactrcpt_{canonical_sha256({'bindingId': receipt.binding_id})[:32]}"
            or canonical_sha256(payload) != row[10]
            or payload.get("bindingId") != receipt.binding_id
            or payload.get("eventIdentityKey") != receipt.event_identity_key
            or payload.get("calendarEventId") != receipt.calendar_event_id
            or payload.get("sourceLinkId") != receipt.source_link_id
            or payload.get("activeRevisionId") != receipt.active_revision_id
            or payload.get("headGeneration") != receipt.head_generation
            or payload.get("activationStatus") != receipt.activation_status
            or payload.get("projectionFingerprintSha256")
            != receipt.projection_fingerprint_sha256
        ):
            raise AcademicAuthorityActivationIntegrityError(
                "stored activation receipt integrity failed"
            )
        return receipt

    @staticmethod
    def _validate_receipt_activation(
        receipt: AcademicAuthorityActivationReceipt,
        row: tuple[Any, ...],
    ) -> None:
        if len(row) < 18:
            raise AcademicAuthorityActivationIntegrityError(
                "stored receipt activation relationship is missing"
            )
        activation_generation = row[11]
        event = _mapping(row[12], "receipt activation event")
        revision = _mapping(row[13], "receipt activation revision")
        authority = _mapping(row[14], "receipt activation authority")
        try:
            validate_calendar_event_payload(event)
            validate_calendar_event_revision_payload(revision)
            validate_academic_calendar_revision_authority(authority)
        except Exception as exc:
            raise AcademicAuthorityActivationIntegrityError(
                "stored receipt activation relationship is invalid"
            ) from exc
        event_projection = event.get("projection")
        revision_projection = revision.get("projection")
        expected_kind = {
            "created": "created",
            "activated": "extension",
        }.get(receipt.activation_status)
        direct_activation = expected_kind is not None
        if (
            row[15] is not True
            or row[16] is not True
            or row[17] is not True
            or activation_generation != receipt.head_generation
            or event.get("calendarEventId") != receipt.calendar_event_id
            or event.get("activeRevisionId") != receipt.active_revision_id
            or revision.get("revisionId") != receipt.active_revision_id
            or revision.get("calendarEventId") != receipt.calendar_event_id
            or authority.get("calendarEventId") != receipt.calendar_event_id
            or authority.get("calendarEventRevisionId")
            != receipt.active_revision_id
            or not _same(event_projection, revision_projection)
            or canonical_sha256(event_projection)
            != receipt.projection_fingerprint_sha256
            or (
                direct_activation
                and (
                    revision.get("kind") != expected_kind
                    or event.get("canonicalCandidateId") != receipt.binding_id
                    or revision.get("sourceCandidateId") != receipt.binding_id
                    or authority.get("representativeSourceLinkId")
                    != receipt.source_link_id
                )
            )
            or (
                receipt.activation_status == "reused"
                and (
                    revision.get("kind") not in {"created", "extension"}
                    or event.get("canonicalCandidateId") == receipt.binding_id
                    or revision.get("sourceCandidateId") == receipt.binding_id
                    or authority.get("representativeSourceLinkId")
                    == receipt.source_link_id
                )
            )
        ):
            raise AcademicAuthorityActivationIntegrityError(
                "stored receipt activation relationship is invalid"
            )

    def read_receipt(
        self, binding_id: str,
    ) -> AcademicAuthorityActivationReceipt | None:
        identifier = validate_binding_id(binding_id)
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    SELECT r.receipt_id, r.binding_id, r.event_identity_key,
                           r.calendar_event_id, r.source_link_id,
                           r.active_revision_id, r.head_generation,
                           r.activation_status,
                           r.projection_fingerprint_sha256, r.receipt_payload,
                           r.receipt_fingerprint_sha256,
                           a.head_generation, a.event_payload,
                           a.revision_payload, a.authority_payload,
                           a.event_digest =
                             encode(sha256(convert_to(a.event_payload::text, 'UTF8')), 'hex'),
                           a.revision_digest =
                             encode(sha256(convert_to(a.revision_payload::text, 'UTF8')), 'hex'),
                           a.authority_digest =
                             encode(sha256(convert_to(a.authority_payload::text, 'UTF8')), 'hex')
                    FROM {_RECEIPT} AS r
                    JOIN {_SOURCE_LINK} AS l
                      ON l.source_link_id = r.source_link_id
                     AND l.binding_id = r.binding_id
                     AND l.event_identity_key = r.event_identity_key
                     AND l.calendar_event_id = r.calendar_event_id
                    JOIN {_IDENTITY} AS i
                      ON i.event_identity_key = r.event_identity_key
                     AND i.calendar_event_id = r.calendar_event_id
                    JOIN noticepilot.academic_live_source_authority_binding AS b
                      ON b.binding_id = l.binding_id
                     AND b.capture_item_id = l.capture_item_id
                    JOIN noticepilot.academic_calendar_event_activation AS a
                      ON a.calendar_event_id = r.calendar_event_id
                     AND a.revision_id = r.active_revision_id
                    WHERE r.binding_id = %s
                    """,
                    (identifier,),
                )
                row = cursor.fetchone()
            if row is None:
                return None
            receipt = self._receipt_from_row(row)
            self._validate_receipt_activation(receipt, row)
            return receipt
        except AcademicAuthorityActivationError:
            raise
        except Exception as exc:
            raise AcademicAuthorityActivationUnavailableError(
                "academic authority activation database operation failed"
            ) from exc
        finally:
            connection.close()

    def persist_receipt(
        self, request: AcademicAuthorityReceiptRequest,
    ) -> AcademicAuthorityActivationReceipt:
        validate_receipt_request(request)
        projection_fingerprint = canonical_sha256(request.projection)
        receipt_id = (
            f"acadactrcpt_{canonical_sha256({'bindingId': request.binding_id})[:32]}"
        )
        payload = {
            "bindingId": request.binding_id,
            "eventIdentityKey": request.event_identity_key,
            "calendarEventId": request.calendar_event_id,
            "sourceLinkId": request.source_link_id,
            "activeRevisionId": request.active_revision_id,
            "headGeneration": request.head_generation,
            "activationStatus": request.activation_status,
            "projectionFingerprintSha256": projection_fingerprint,
        }
        fingerprint = canonical_sha256(payload)
        connection = self._connect()
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure(cursor)
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (f"noticepilot:qrs-activation-receipt:{request.binding_id}",),
                    )
                    cursor.execute(
                        f"""
                        SELECT r.receipt_id, r.binding_id, r.event_identity_key,
                               r.calendar_event_id, r.source_link_id,
                               r.active_revision_id, r.head_generation,
                               r.activation_status,
                               r.projection_fingerprint_sha256,
                               r.receipt_payload, r.receipt_fingerprint_sha256,
                               a.head_generation, a.event_payload,
                               a.revision_payload, a.authority_payload,
                               a.event_digest =
                                 encode(sha256(convert_to(a.event_payload::text, 'UTF8')), 'hex'),
                               a.revision_digest =
                                 encode(sha256(convert_to(a.revision_payload::text, 'UTF8')), 'hex'),
                               a.authority_digest =
                                 encode(sha256(convert_to(a.authority_payload::text, 'UTF8')), 'hex')
                        FROM {_RECEIPT} AS r
                        JOIN noticepilot.academic_calendar_event_activation AS a
                          ON a.calendar_event_id = r.calendar_event_id
                         AND a.revision_id = r.active_revision_id
                        WHERE r.binding_id = %s
                        FOR UPDATE OF r
                        """,
                        (request.binding_id,),
                    )
                    existing = cursor.fetchone()
                    if existing is not None:
                        receipt = self._receipt_from_row(existing)
                        self._validate_receipt_activation(receipt, existing)
                        if (
                            receipt.receipt_id != receipt_id
                            or receipt.binding_id != request.binding_id
                            or receipt.event_identity_key
                            != request.event_identity_key
                            or receipt.source_link_id != request.source_link_id
                            or receipt.calendar_event_id
                            != request.calendar_event_id
                            or receipt.active_revision_id
                            != request.active_revision_id
                            or receipt.head_generation
                            != request.head_generation
                            or receipt.activation_status
                            != request.activation_status
                            or receipt.projection_fingerprint_sha256
                            != projection_fingerprint
                        ):
                            raise AcademicAuthorityActivationConflictError(
                                "activation_receipt_conflict"
                            )
                        return receipt
                    cursor.execute(
                        """
                        SELECT a.head_generation,
                               a.event_payload->'projection',
                               a.revision_payload->'projection',
                               a.authority_payload->>'representativeSourceLinkId',
                               h.active_revision_id, h.head_generation,
                               a.event_payload->>'canonicalCandidateId',
                               a.revision_payload->>'sourceCandidateId',
                               a.revision_payload->>'kind'
                        FROM noticepilot.academic_calendar_event_activation AS a
                        LEFT JOIN noticepilot.academic_calendar_event_head AS h
                          ON h.calendar_event_id = a.calendar_event_id
                        WHERE a.calendar_event_id = %s
                          AND a.revision_id = %s
                        """,
                        (
                            request.calendar_event_id,
                            request.active_revision_id,
                        ),
                    )
                    activation = cursor.fetchone()
                    if (
                        activation is None
                        or int(activation[0]) != request.head_generation
                        or not _same(
                            _mapping(activation[1], "event projection"),
                            request.projection,
                        )
                        or not _same(
                            _mapping(activation[2], "revision projection"),
                            request.projection,
                        )
                        or (
                            request.activation_status != "reused"
                            and activation[3] != request.source_link_id
                        )
                        or (
                            request.activation_status == "reused"
                            and (
                                activation[4] != request.active_revision_id
                                or int(activation[5]) != request.head_generation
                                or activation[6] == request.binding_id
                                or activation[7] == request.binding_id
                                or activation[3] == request.source_link_id
                                or activation[8] not in {"created", "extension"}
                            )
                        )
                        or (
                            request.activation_status in {"created", "activated"}
                            and (
                                activation[6] != request.binding_id
                                or activation[7] != request.binding_id
                                or activation[3] != request.source_link_id
                                or activation[8]
                                != (
                                    "created"
                                    if request.activation_status == "created"
                                    else "extension"
                                )
                            )
                        )
                    ):
                        raise AcademicAuthorityActivationIntegrityError(
                            "active revision does not match activation receipt"
                        )
                    if self.failure_point == "before_receipt_insert":
                        raise AcademicAuthorityActivationInjectedFailure(
                            "injected receipt failure"
                        )
                    cursor.execute(
                        f"""
                        INSERT INTO {_RECEIPT} (
                          receipt_id, binding_id, event_identity_key,
                          calendar_event_id, source_link_id,
                          active_revision_id, head_generation,
                          activation_status, projection_fingerprint_sha256,
                          receipt_payload, receipt_fingerprint_sha256,
                          recorded_at
                        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                        """,
                        (
                            receipt_id,
                            request.binding_id,
                            request.event_identity_key,
                            request.calendar_event_id,
                            request.source_link_id,
                            request.active_revision_id,
                            request.head_generation,
                            request.activation_status,
                            projection_fingerprint,
                            self._jsonb(payload),
                            fingerprint,
                        ),
                    )
                    cursor.execute(
                        f"""
                        SELECT receipt_id, binding_id, event_identity_key,
                               calendar_event_id, source_link_id,
                               active_revision_id, head_generation,
                               activation_status,
                               projection_fingerprint_sha256,
                               receipt_payload, receipt_fingerprint_sha256
                        FROM {_RECEIPT} WHERE binding_id = %s
                        """,
                        (request.binding_id,),
                    )
                    existing = cursor.fetchone()
                    receipt = self._receipt_from_row(existing)
                    if (
                        receipt.receipt_id != receipt_id
                        or receipt.calendar_event_id != request.calendar_event_id
                        or receipt.active_revision_id != request.active_revision_id
                        or receipt.head_generation != request.head_generation
                        or receipt.projection_fingerprint_sha256
                        != projection_fingerprint
                    ):
                        raise AcademicAuthorityActivationConflictError(
                            "activation_receipt_conflict"
                        )
            return receipt
        except AcademicAuthorityActivationError:
            raise
        except Exception as exc:
            raise AcademicAuthorityActivationUnavailableError(
                "academic authority activation database operation failed"
            ) from exc
        finally:
            connection.close()


__all__ = [
    "ACADEMIC_AUTHORITY_ACTIVATION_MIGRATION_VERSION",
    "AcademicAuthorityActivationInjectedFailure",
    "PostgresAcademicAuthorityActivationStore",
]
