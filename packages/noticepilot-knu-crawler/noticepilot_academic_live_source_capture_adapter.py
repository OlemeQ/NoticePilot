"""Convert parser output into a source-only immutable capture request.

This adapter deliberately drops every classification and publication field from
the parser model.  Parent matching and academic-year assignment belong to a
later stage and cannot enter the live-source observation store.
"""
from __future__ import annotations

from typing import Iterable, Mapping

from persistence.academic_live_source_store import (
    AcademicLiveSourceCaptureItem,
    AcademicLiveSourceCaptureRequest,
    AcademicLiveSourceValidationError,
)


_SCOPE_BY_BOARD = {"714": "chuncheon_samcheok", "873": "gangneung_wonju"}


def _value(record: object, name: str) -> object:
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def capture_request_from_parser_records(
    *,
    capture_id: str,
    board_id: str,
    requested_url: str,
    effective_url: str,
    fetched_at: str,
    http_status: int,
    content_type: str | None,
    etag: str | None,
    last_modified: str | None,
    body_bytes: bytes,
    parser_name: str,
    parser_version: str,
    records: Iterable[object],
) -> AcademicLiveSourceCaptureRequest:
    """Preserve only raw source identity, URL, ordinal, and source-native item."""
    scope = _SCOPE_BY_BOARD.get(board_id)
    if scope is None:
        raise AcademicLiveSourceValidationError("invalid board_id")
    items: list[AcademicLiveSourceCaptureItem] = []
    for ordinal, record in enumerate(records):
        pst_sn = _value(record, "source_item_id")
        if pst_sn is None:
            pst_sn = _value(record, "pstSn")
        source_url = _value(record, "source_url")
        raw_item = _value(record, "raw_source_item")
        if raw_item is None:
            raw_item = _value(record, "source_record")
        if not isinstance(raw_item, Mapping):
            raise AcademicLiveSourceValidationError("parser record lacks source-native item")
        if not isinstance(source_url, str):
            raise AcademicLiveSourceValidationError("parser record lacks source URL")
        items.append(AcademicLiveSourceCaptureItem(
            pst_sn=str(pst_sn), source_url=source_url, source_ordinal=ordinal,
            source_record=dict(raw_item),
        ))
    return AcademicLiveSourceCaptureRequest(
        capture_id=capture_id,
        institution_id="kangwon.ac.kr",
        board_id=board_id,
        academic_scope_id=scope,
        requested_url=requested_url,
        effective_url=effective_url,
        fetched_at=fetched_at,
        http_status=http_status,
        content_type=content_type,
        etag=etag,
        last_modified=last_modified,
        body_bytes=body_bytes,
        parser_name=parser_name,
        parser_version=parser_version,
        source_items=tuple(items),
    )


__all__ = ["capture_request_from_parser_records"]
