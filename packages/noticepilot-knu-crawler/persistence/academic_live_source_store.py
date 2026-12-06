"""Source-native contract for immutable academic live-source observations."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Protocol

from noticepilot_postgres_persistence import canonical_sha256


_CAPTURE_SCHEMA_VERSION = "noticepilot.academicLiveSourceCapture.v0.1"
_SOURCE_SCOPES = {
    "714": "chuncheon_samcheok",
    "873": "gangneung_wonju",
}
_FORBIDDEN_CLASSIFICATION_FIELDS = {
    "academicYear", "academic_year", "searchYear", "search_year", "occurrenceYear",
    "occurrence_year", "term", "bundle", "subscriptionBundle", "publishable",
    "authorityStatus", "authority_status", "calendarEventId", "activation",
}
_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_PST_SN = re.compile(r"^[0-9]+$")


class AcademicLiveSourceError(RuntimeError):
    """Base exception that never exposes database configuration."""


class AcademicLiveSourceValidationError(AcademicLiveSourceError, ValueError):
    pass


class AcademicLiveSourceConflictError(AcademicLiveSourceError):
    def __init__(self, reason: str = "capture_id_conflict") -> None:
        super().__init__(reason)
        self.reason = reason


class AcademicLiveSourceIntegrityError(AcademicLiveSourceError):
    pass


class AcademicLiveSourceUnavailableError(AcademicLiveSourceError):
    pass


class AcademicLiveSourceAmbiguousCommitError(AcademicLiveSourceError):
    pass


@dataclass(frozen=True)
class AcademicLiveSourceCaptureItem:
    pst_sn: str
    source_url: str
    source_ordinal: int
    source_record: Mapping[str, object]


@dataclass(frozen=True)
class AcademicLiveSourceCaptureRequest:
    capture_id: str
    institution_id: str
    board_id: str
    academic_scope_id: str
    requested_url: str
    effective_url: str
    fetched_at: str
    http_status: int
    content_type: str | None
    etag: str | None
    last_modified: str | None
    body_bytes: bytes
    parser_name: str
    parser_version: str
    source_items: tuple[AcademicLiveSourceCaptureItem, ...]


@dataclass(frozen=True)
class NormalizedAcademicLiveSourceCapture:
    request: AcademicLiveSourceCaptureRequest
    capture_row_id: str
    body_length: int
    body_sha256: str
    capture_manifest: Mapping[str, object]
    capture_fingerprint: str
    items: tuple[Mapping[str, object], ...]


@dataclass(frozen=True)
class AcademicLiveSourceCaptureResult:
    status: str
    capture_row_id: str
    capture_id: str
    item_count: int
    body_sha256: str
    capture_fingerprint: str


class AcademicLiveSourceStore(Protocol):
    def persist(self, request: AcademicLiveSourceCaptureRequest) -> AcademicLiveSourceCaptureResult:
        ...


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AcademicLiveSourceValidationError(f"invalid {label}")
    return value.strip()


def _optional_text(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _text(value, label)


def _timestamp(value: object) -> str:
    text = _text(value, "fetched_at")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AcademicLiveSourceValidationError("invalid fetched_at") from exc
    if parsed.tzinfo is None:
        raise AcademicLiveSourceValidationError("invalid fetched_at")
    return text


def _opaque(prefix: str, material: Mapping[str, object]) -> str:
    return f"{prefix}_{canonical_sha256(material)[:32]}"


def validate_academic_live_source_capture_request(
    request: AcademicLiveSourceCaptureRequest,
) -> NormalizedAcademicLiveSourceCapture:
    if not isinstance(request, AcademicLiveSourceCaptureRequest):
        raise AcademicLiveSourceValidationError("invalid capture request")
    capture_id = _text(request.capture_id, "capture_id")
    if not isinstance(request.institution_id, str) or request.institution_id != "kangwon.ac.kr":
        raise AcademicLiveSourceValidationError("invalid institution_id")
    board_id = request.board_id
    scope = _SOURCE_SCOPES.get(board_id)
    if scope is None or request.academic_scope_id != scope:
        raise AcademicLiveSourceValidationError("invalid board scope")
    requested_url = _text(request.requested_url, "requested_url")
    effective_url = _text(request.effective_url, "effective_url")
    fetched_at = _timestamp(request.fetched_at)
    if isinstance(request.http_status, bool) or not isinstance(request.http_status, int) or not 200 <= request.http_status <= 299:
        raise AcademicLiveSourceValidationError("invalid http_status")
    if not isinstance(request.body_bytes, bytes) or not request.body_bytes:
        raise AcademicLiveSourceValidationError("invalid body_bytes")
    parser_name = _text(request.parser_name, "parser_name")
    parser_version = _text(request.parser_version, "parser_version")
    content_type = _optional_text(request.content_type, "content_type")
    etag = _optional_text(request.etag, "etag")
    last_modified = _optional_text(request.last_modified, "last_modified")
    if not isinstance(request.source_items, tuple):
        raise AcademicLiveSourceValidationError("invalid source_items")

    normalized_items: list[dict[str, object]] = []
    seen_pst: set[str] = set()
    seen_ordinal: set[int] = set()
    for item in request.source_items:
        if not isinstance(item, AcademicLiveSourceCaptureItem):
            raise AcademicLiveSourceValidationError("invalid source item")
        pst_sn = _text(item.pst_sn, "pst_sn")
        if not _PST_SN.fullmatch(pst_sn):
            raise AcademicLiveSourceValidationError("invalid pst_sn")
        if isinstance(item.source_ordinal, bool) or not isinstance(item.source_ordinal, int) or item.source_ordinal < 0:
            raise AcademicLiveSourceValidationError("invalid source_ordinal")
        source_url = _text(item.source_url, "source_url")
        if not isinstance(item.source_record, Mapping) or not item.source_record:
            raise AcademicLiveSourceValidationError("invalid source_record")
        record = dict(item.source_record)
        if _FORBIDDEN_CLASSIFICATION_FIELDS.intersection(record):
            raise AcademicLiveSourceValidationError("source record contains derived classification")
        if record.get("pstSn") is not None and str(record["pstSn"]) != pst_sn:
            raise AcademicLiveSourceValidationError("source record identity mismatch")
        if pst_sn in seen_pst or item.source_ordinal in seen_ordinal:
            raise AcademicLiveSourceValidationError("duplicate source item")
        seen_pst.add(pst_sn)
        seen_ordinal.add(item.source_ordinal)
        normalized_items.append({
            "pstSn": pst_sn,
            "sourceUrl": source_url,
            "sourceOrdinal": item.source_ordinal,
            "sourceRecord": record,
            "recordFingerprint": canonical_sha256(record),
            "captureItemId": _opaque("accliveitem", {
                "institution": request.institution_id,
                "board": board_id,
                "captureId": capture_id,
                "pstSn": pst_sn,
            }),
        })
    normalized_items.sort(key=lambda item: (int(item["sourceOrdinal"]), str(item["pstSn"])))
    body_length = len(request.body_bytes)
    body_sha256 = hashlib.sha256(request.body_bytes).hexdigest()
    manifest_items = [{
        "pstSn": item["pstSn"],
        "sourceOrdinal": item["sourceOrdinal"],
        "sourceUrl": item["sourceUrl"],
        "recordFingerprint": item["recordFingerprint"],
    } for item in normalized_items]
    manifest: dict[str, object] = {
        "schemaVersion": _CAPTURE_SCHEMA_VERSION,
        "captureId": capture_id,
        "institution": request.institution_id,
        "board": board_id,
        "scope": scope,
        "requestedUrl": requested_url,
        "effectiveUrl": effective_url,
        "fetchedAt": fetched_at,
        "httpStatus": request.http_status,
        "contentType": content_type,
        "etag": etag,
        "lastModified": last_modified,
        "bodyLength": body_length,
        "bodySha256": body_sha256,
        "parserName": parser_name,
        "parserVersion": parser_version,
        "itemCount": len(normalized_items),
        "items": manifest_items,
    }
    fingerprint = canonical_sha256(manifest)
    row_id = _opaque("acclivecap", {
        "institution": request.institution_id,
        "board": board_id,
        "captureId": capture_id,
    })
    return NormalizedAcademicLiveSourceCapture(
        request=AcademicLiveSourceCaptureRequest(
            capture_id=capture_id, institution_id=request.institution_id, board_id=board_id,
            academic_scope_id=scope, requested_url=requested_url, effective_url=effective_url,
            fetched_at=fetched_at, http_status=request.http_status, content_type=content_type,
            etag=etag, last_modified=last_modified, body_bytes=request.body_bytes,
            parser_name=parser_name, parser_version=parser_version, source_items=request.source_items,
        ),
        capture_row_id=row_id, body_length=body_length, body_sha256=body_sha256,
        capture_manifest=manifest, capture_fingerprint=fingerprint, items=tuple(normalized_items),
    )


__all__ = [
    "AcademicLiveSourceAmbiguousCommitError", "AcademicLiveSourceCaptureItem",
    "AcademicLiveSourceCaptureRequest", "AcademicLiveSourceCaptureResult", "AcademicLiveSourceConflictError",
    "AcademicLiveSourceError", "AcademicLiveSourceIntegrityError", "AcademicLiveSourceStore",
    "AcademicLiveSourceUnavailableError", "AcademicLiveSourceValidationError",
    "NormalizedAcademicLiveSourceCapture", "validate_academic_live_source_capture_request",
]
