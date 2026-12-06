"""Strict fixture representation of verified academic-year parent authority.

The fixture stores transcribed structured rows and the verified PDF digest; it
never stores or distributes the parent PDF.  A row's academic year is supplied
only by ``parentDocument.academicYear`` membership, never by its dates.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Mapping

from noticepilot_postgres_persistence import canonical_sha256


SCHEMA_VERSION = "noticepilot.academicParentSchedule.v0.1"
PARENT_DOCUMENT_ID = "knu-academic-calendar-2026"
ROW_ID_RE = re.compile(r"^acadparentrow_[0-9a-f]{32}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ROW_KEYS = frozenset({
    "parentRowId", "sourceOrdinal", "sourceText", "normalizedTitle", "normalizedStart", "normalizedEnd",
    "semanticEventCode", "academicPhase", "termEvidence", "scopeEvidence", "warningCodes", "rowFingerprintSha256",
})
DOCUMENT_KEYS = frozenset({
    "parentDocumentId", "institutionId", "academicYear", "title", "articleNo", "attachNo", "officialDownloadUrl",
    "sha256", "containsNextCalendarYearContinuation",
})


class AcademicParentScheduleValidationError(ValueError):
    """Parent document or transcribed parent-row evidence is invalid."""


def _strict_keys(value: Mapping[str, Any], expected: frozenset[str], path: str) -> None:
    if set(value) != expected:
        raise AcademicParentScheduleValidationError(f"{path} has unexpected or missing fields")


def _text(value: Any, path: str, *, max_length: int = 500) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise AcademicParentScheduleValidationError(f"{path} must be a non-empty bounded string")
    return value


def _date(value: Any, path: str) -> date:
    if not isinstance(value, str):
        raise AcademicParentScheduleValidationError(f"{path} must be an ISO date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise AcademicParentScheduleValidationError(f"{path} must be an ISO date") from exc


def _normalized_text(value: str) -> str:
    return " ".join(value.split())


def parent_row_id(parent_document_id: str, row: Mapping[str, Any]) -> str:
    """Produce a stable opaque ID from document, normalized evidence, and ordinal."""
    material = {
        "parentDocumentId": parent_document_id,
        "sourceText": _normalized_text(str(row.get("sourceText", ""))),
        "normalizedTitle": _normalized_text(str(row.get("normalizedTitle", ""))),
        "normalizedStart": row.get("normalizedStart"),
        "normalizedEnd": row.get("normalizedEnd"),
        "sourceOrdinal": row.get("sourceOrdinal"),
    }
    return f"acadparentrow_{canonical_sha256(material)[:32]}"


def _row_fingerprint_material(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: row[key] for key in sorted(ROW_KEYS - {"parentRowId", "rowFingerprintSha256"})}


def _load(value: Path | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(value, Path):
        try:
            value = json.loads(value.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AcademicParentScheduleValidationError("parent schedule fixture cannot be loaded") from exc
    if not isinstance(value, Mapping):
        raise AcademicParentScheduleValidationError("parent schedule fixture must be an object")
    return value


def load_academic_parent_schedule(value: Path | Mapping[str, Any]) -> dict[str, Any]:
    """Validate the verified 2026 parent document and its explicit row evidence."""
    document = _load(value)
    _strict_keys(document, frozenset({"schemaVersion", "parentDocument", "rows"}), "schedule")
    if document["schemaVersion"] != SCHEMA_VERSION:
        raise AcademicParentScheduleValidationError("unsupported parent schedule schemaVersion")
    parent = document["parentDocument"]
    if not isinstance(parent, Mapping):
        raise AcademicParentScheduleValidationError("parentDocument must be an object")
    _strict_keys(parent, DOCUMENT_KEYS, "parentDocument")
    if (
        parent["parentDocumentId"] != PARENT_DOCUMENT_ID
        or parent["institutionId"] != "kangwon.ac.kr"
        or parent["academicYear"] != 2026
        or parent["title"] != "2026학년도 학사력"
        or parent["articleNo"] != "546974"
        or parent["attachNo"] != "581369"
        or parent["sha256"] != "fda08ec20952def1617595f83aefa5c75cf34877a118939a4daf99d89625953e"
        or parent["containsNextCalendarYearContinuation"] is not True
    ):
        raise AcademicParentScheduleValidationError("parentDocument does not match verified academic authority")
    if not isinstance(parent["officialDownloadUrl"], str) or parent["officialDownloadUrl"] != (
        "https://german.kangwon.ac.kr/german/community/notice.do?articleNo=546974&attachNo=581369&mode=download"
    ):
        raise AcademicParentScheduleValidationError("parentDocument officialDownloadUrl is invalid")

    rows = document["rows"]
    if not isinstance(rows, list) or not rows:
        raise AcademicParentScheduleValidationError("rows must be a non-empty array")
    normalized_rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_ordinals: set[int] = set()
    for index, raw_row in enumerate(rows):
        if not isinstance(raw_row, Mapping):
            raise AcademicParentScheduleValidationError(f"rows[{index}] must be an object")
        _strict_keys(raw_row, ROW_KEYS, f"rows[{index}]")
        row = dict(raw_row)
        ordinal = row["sourceOrdinal"]
        if not isinstance(ordinal, int) or isinstance(ordinal, bool) or ordinal < 0 or ordinal in seen_ordinals:
            raise AcademicParentScheduleValidationError("sourceOrdinal must be a unique non-negative integer")
        start = _date(row["normalizedStart"], "normalizedStart")
        end = _date(row["normalizedEnd"], "normalizedEnd")
        if end < start:
            raise AcademicParentScheduleValidationError("normalizedEnd cannot precede normalizedStart")
        for field in ("sourceText", "normalizedTitle", "semanticEventCode", "academicPhase", "scopeEvidence"):
            _text(row[field], field)
        evidence = row["termEvidence"]
        warnings = row["warningCodes"]
        if not isinstance(evidence, list) or not evidence or any(not isinstance(item, str) or not item.strip() for item in evidence):
            raise AcademicParentScheduleValidationError("termEvidence must be a non-empty string array")
        if not isinstance(warnings, list) or any(not isinstance(item, str) or not item for item in warnings):
            raise AcademicParentScheduleValidationError("warningCodes must be a unique string array")
        if len(warnings) != len(set(warnings)):
            raise AcademicParentScheduleValidationError("warningCodes must be a unique string array")
        if row["scopeEvidence"] != "parent_document_global":
            raise AcademicParentScheduleValidationError("parent rows must preserve parent_document_global scope evidence")
        expected_id = parent_row_id(parent["parentDocumentId"], row)
        if not isinstance(row["parentRowId"], str) or not ROW_ID_RE.fullmatch(row["parentRowId"]) or row["parentRowId"] != expected_id:
            raise AcademicParentScheduleValidationError("parentRowId is not its deterministic natural-evidence ID")
        expected_fingerprint = canonical_sha256(_row_fingerprint_material(row))
        if not isinstance(row["rowFingerprintSha256"], str) or not SHA256_RE.fullmatch(row["rowFingerprintSha256"]) or row["rowFingerprintSha256"] != expected_fingerprint:
            raise AcademicParentScheduleValidationError("rowFingerprintSha256 does not match row evidence")
        if row["parentRowId"] in seen_ids:
            raise AcademicParentScheduleValidationError("parentRowId must be unique")
        seen_ids.add(row["parentRowId"])
        seen_ordinals.add(ordinal)
        normalized_rows.append(row)
    return {"schemaVersion": SCHEMA_VERSION, "parentDocument": dict(parent), "rows": normalized_rows}


__all__ = [
    "AcademicParentScheduleValidationError",
    "PARENT_DOCUMENT_ID",
    "SCHEMA_VERSION",
    "load_academic_parent_schedule",
    "parent_row_id",
]
