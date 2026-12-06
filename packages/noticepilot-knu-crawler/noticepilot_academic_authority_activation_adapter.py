"""Binding-ID-only QRS activation adapter."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Callable, Mapping

from noticepilot_postgres_persistence import canonical_json_bytes, canonical_sha256
from persistence.academic_authority_activation_store import (
    AcademicAuthorityActivationResult,
    AcademicAuthorityActivationStore,
    AcademicAuthorityReceiptRequest,
    projection_for,
    validate_approved_candidate,
    validate_binding_id,
)
from persistence.academic_companion_store import (
    AcademicActivationRequest,
    AcademicConflictError,
    AcademicNotFoundError,
)
from persistence.postgres_academic_authority_activation_store import (
    PostgresAcademicAuthorityActivationStore,
)
from persistence.postgres_academic_companion_store import (
    PostgresAcademicCompanionStore,
)


class AcademicAuthorityActivationRejectedError(ValueError):
    """The persisted binding is not eligible for automatic activation."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _opaque(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(16)}"


def _same_projection(left: object, right: object) -> bool:
    return canonical_json_bytes(left) == canonical_json_bytes(right)


class AcademicAuthorityActivationAdapter:
    """Coordinates immutable QRS provenance around the atomic 0003 store."""

    def __init__(
        self,
        *,
        authority_store: AcademicAuthorityActivationStore,
        companion_store: object,
        now: Callable[[], str] | None = None,
        opaque: Callable[[str], str] | None = None,
    ) -> None:
        self.authority_store = authority_store
        self.companion_store = companion_store
        self._now = now or _utc_now
        self._opaque = opaque or _opaque

    @classmethod
    def from_database_url(
        cls,
        database_url: str,
        *,
        failure_point: str | None = None,
    ) -> "AcademicAuthorityActivationAdapter":
        return cls(
            authority_store=PostgresAcademicAuthorityActivationStore(
                database_url=database_url,
                failure_point=failure_point,
            ),
            companion_store=PostgresAcademicCompanionStore(
                database_url=database_url,
            ),
        )

    @staticmethod
    def _active_context(companion_store: object, event_id: str):
        try:
            return companion_store.load_active_context(event_id)
        except AcademicNotFoundError:
            return None

    def _receipt_result(self, status: str, receipt) -> AcademicAuthorityActivationResult:
        return AcademicAuthorityActivationResult(
            status=status,
            binding_id=receipt.binding_id,
            calendar_event_id=receipt.calendar_event_id,
            active_revision_id=receipt.active_revision_id,
            head_generation=receipt.head_generation,
        )

    def _write_receipt(
        self,
        *,
        candidate,
        identity,
        source_link,
        status: str,
        active_revision_id: str,
        head_generation: int,
        projection: Mapping[str, object],
        result_status: str | None = None,
    ) -> AcademicAuthorityActivationResult:
        receipt = self.authority_store.persist_receipt(
            AcademicAuthorityReceiptRequest(
                binding_id=candidate.binding_id,
                event_identity_key=identity.event_identity_key,
                calendar_event_id=identity.calendar_event_id,
                source_link_id=source_link.source_link_id,
                active_revision_id=active_revision_id,
                head_generation=head_generation,
                activation_status=status,
                projection=projection,
            )
        )
        persisted_status = getattr(receipt, "activation_status", status)
        public_status = (
            result_status
            if result_status is not None
            else status if persisted_status == status else "already_applied"
        )
        return AcademicAuthorityActivationResult(
            status=public_status,
            binding_id=candidate.binding_id,
            calendar_event_id=identity.calendar_event_id,
            active_revision_id=active_revision_id,
            head_generation=head_generation,
        )

    def _activation_request(
        self,
        *,
        candidate,
        identity,
        source_link,
        projection: Mapping[str, object],
        active_context,
    ) -> AcademicActivationRequest:
        recorded_at = self._now()
        revision_id = self._opaque("evrev")
        source_notice_id = f"knu-{candidate.board_id}-{candidate.pst_sn}"
        if active_context is None:
            revision_number = 1
            sequence = 0
            previous_revision_id = None
            expected_generation = None
            kind = "created"
            relation_basis = "singleton"
            created_at = recorded_at
        else:
            active_event = active_context["calendarEvent"]
            revision_number = int(active_event["revisionNumber"]) + 1
            sequence = int(active_event["sequence"]) + 1
            previous_revision_id = str(active_event["activeRevisionId"])
            expected_generation = int(active_context["headGeneration"])
            kind = "extension"
            relation_basis = "extension"
            created_at = str(active_event["createdAt"])
        event = {
            "schemaVersion": "noticepilot.calendarEventRegistryEvent.v0.1",
            "calendarEventId": identity.calendar_event_id,
            "idStrategy": "registry_assigned_opaque_v0",
            "registryId": "academic-authority-qrs-v0.1",
            "canonicalCandidateId": candidate.binding_id,
            "canonicalSourceNoticeId": source_notice_id,
            "sourceCandidateIds": [candidate.binding_id],
            "sourceNoticeIds": [source_notice_id],
            "relationBasis": relation_basis,
            "projection": dict(projection),
            "status": "published" if active_context is None else "updated",
            "revisionNumber": revision_number,
            "sequence": sequence,
            "activeRevisionId": revision_id,
            "version": revision_number,
            "createdAt": created_at,
            "updatedAt": recorded_at,
            "icsUidMigrationPerformed": False,
        }
        revision = {
            "schemaVersion": "noticepilot.calendarEventRevision.v0.1",
            "revisionId": revision_id,
            "calendarEventId": identity.calendar_event_id,
            "revisionNumber": revision_number,
            "sequence": sequence,
            "kind": kind,
            "sourceCandidateId": candidate.binding_id,
            "previousRevisionId": previous_revision_id,
            "projection": dict(projection),
            "active": True,
            "recordedAt": recorded_at,
            "evidencePairIds": [],
        }
        authority = {
            "schemaVersion": "noticepilot.academicCalendarRevisionAuthority.v0.1",
            "calendarEventId": identity.calendar_event_id,
            "calendarEventRevisionId": revision_id,
            "reconciliationDomain": "official_academic_calendar",
            "academicCalendarScopeId": candidate.academic_scope_id,
            "reviewState": "auto_confirmed",
            "hasValidNormalizedDate": True,
            "hasAuthoritativeOperationalDate": True,
            "representativeSourceLinkId": source_link.source_link_id,
            "representativeSourcePublicationStatus": candidate.source_publication_status,
        }
        return AcademicActivationRequest(
            calendar_event=event,
            revision=revision,
            authority=authority,
            expected_active_revision_id=previous_revision_id,
            expected_head_generation=expected_generation,
        )

    def activate(self, binding_id: str) -> AcademicAuthorityActivationResult:
        identifier = validate_binding_id(binding_id)
        try:
            candidate = self.authority_store.load_candidate(identifier)
            validate_approved_candidate(candidate)
        except Exception as exc:
            from persistence.academic_authority_activation_store import (
                AcademicAuthorityActivationValidationError,
                AcademicAuthorityActivationIntegrityError,
            )
            if isinstance(
                exc,
                (
                    AcademicAuthorityActivationValidationError,
                    AcademicAuthorityActivationIntegrityError,
                ),
            ):
                raise AcademicAuthorityActivationRejectedError(
                    "persisted binding is not approved for activation"
                ) from exc
            raise

        identity, source_link = self.authority_store.prepare_activation(candidate)
        projection = projection_for(candidate)
        existing_receipt = self.authority_store.read_receipt(identifier)
        if existing_receipt is not None:
            if (
                existing_receipt.event_identity_key
                != identity.event_identity_key
                or existing_receipt.calendar_event_id
                != identity.calendar_event_id
                or existing_receipt.source_link_id
                != source_link.source_link_id
                or existing_receipt.projection_fingerprint_sha256
                != canonical_sha256(projection)
            ):
                raise AcademicAuthorityActivationRejectedError(
                    "persisted receipt identity is inconsistent"
                )
            return self._receipt_result("already_applied", existing_receipt)

        historical = self.authority_store.find_binding_activation(
            candidate, identity, source_link, projection
        )
        if historical is not None:
            return self._write_receipt(
                candidate=candidate,
                identity=identity,
                source_link=source_link,
                status=historical.activation_status,
                active_revision_id=historical.active_revision_id,
                head_generation=historical.head_generation,
                projection=projection,
                result_status="reused",
            )
        # The companion store is the event-level CAS authority. A stale-head
        # race is resolved once by reloading its committed head.
        for attempt in range(2):
            active_context = self._active_context(
                self.companion_store, identity.calendar_event_id
            )
            if active_context is not None and _same_projection(
                active_context["calendarEvent"]["projection"], projection
            ):
                # A same-binding activation may have committed between the
                # pre-head historical lookup and this head read. Preserve its
                # original receipt status so strict replay comparison remains
                # deterministic under concurrency.
                concurrent_history = self.authority_store.find_binding_activation(
                    candidate, identity, source_link, projection
                )
                if concurrent_history is not None:
                    return self._write_receipt(
                        candidate=candidate,
                        identity=identity,
                        source_link=source_link,
                        status=concurrent_history.activation_status,
                        active_revision_id=concurrent_history.active_revision_id,
                        head_generation=concurrent_history.head_generation,
                        projection=projection,
                        result_status="reused",
                    )
                return self._write_receipt(
                    candidate=candidate,
                    identity=identity,
                    source_link=source_link,
                    status="reused",
                    active_revision_id=str(
                        active_context["calendarEvent"]["activeRevisionId"]
                    ),
                    head_generation=int(active_context["headGeneration"]),
                    projection=projection,
                )
            if active_context is not None and (
                candidate.resolution_status != "strict_extension_match"
            ):
                raise AcademicAuthorityActivationRejectedError(
                    "only an approved strict extension may revise an active event"
                )
            request = self._activation_request(
                candidate=candidate,
                identity=identity,
                source_link=source_link,
                projection=projection,
                active_context=active_context,
            )
            try:
                activated = self.companion_store.activate(request)
                status = (
                    "created"
                    if activated.status == "created"
                    else "activated"
                )
                return self._write_receipt(
                    candidate=candidate,
                    identity=identity,
                    source_link=source_link,
                    status=status,
                    active_revision_id=activated.active_revision_id,
                    head_generation=int(activated.head_generation),
                    projection=projection,
                )
            except AcademicConflictError as exc:
                if str(exc) != "stale_head" or attempt != 0:
                    raise
        raise AcademicAuthorityActivationRejectedError("activation did not converge")


def activate_academic_authority_binding(
    binding_id: str, *, database_url: str,
) -> AcademicAuthorityActivationResult:
    """Public binding-ID-only function; database URL is trusted configuration."""
    return AcademicAuthorityActivationAdapter.from_database_url(database_url).activate(
        binding_id
    )


__all__ = [
    "AcademicAuthorityActivationAdapter",
    "AcademicAuthorityActivationRejectedError",
    "activate_academic_authority_binding",
]
