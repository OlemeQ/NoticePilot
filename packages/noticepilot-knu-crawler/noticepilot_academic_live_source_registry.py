"""Strict, academic-only registry for official KNU live source boards.

This deliberately does not load or extend the General Notice board registry.
The source-layer institution identifier is ``kangwon.ac.kr`` rather than the
product-level ``kangwon`` identifier.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse


SCHEMA_VERSION = "noticepilot.academicLiveSourceRegistry.v0.1"
INSTITUTION_ID = "kangwon.ac.kr"
EXPECTED_SOURCES = {
    "714": ("chuncheon_samcheok", "https://www.kangwon.ac.kr/ko/bbs/714/list.do"),
    "873": ("gangneung_wonju", "https://www.kangwon.ac.kr/ko/bbs/873/list.do"),
}


class AcademicLiveSourceRegistryValidationError(ValueError):
    """The academic source registry is malformed or outside its fixed scope."""


def _load(value: Path | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(value, Path):
        try:
            value = json.loads(value.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AcademicLiveSourceRegistryValidationError("academic source registry cannot be loaded") from exc
    if not isinstance(value, Mapping):
        raise AcademicLiveSourceRegistryValidationError("academic source registry must be an object")
    return value


def _strict_keys(value: Mapping[str, Any], expected: set[str], path: str) -> None:
    if set(value) != expected:
        raise AcademicLiveSourceRegistryValidationError(f"{path} has unexpected or missing fields")


def _official_https_url(value: Any, board_id: str) -> str:
    if not isinstance(value, str) or not value:
        raise AcademicLiveSourceRegistryValidationError("listUrl must be a non-empty string")
    parsed = urlparse(value)
    expected_scope, expected_url = EXPECTED_SOURCES[board_id]
    del expected_scope
    if parsed.scheme != "https" or parsed.netloc != "www.kangwon.ac.kr" or value != expected_url:
        raise AcademicLiveSourceRegistryValidationError("listUrl must be the exact official HTTPS source URL")
    return value


def load_academic_live_source_registry(value: Path | Mapping[str, Any]) -> dict[str, Any]:
    """Load the fixed two-board academic source registry with no general aliases."""
    document = _load(value)
    _strict_keys(document, {"schemaVersion", "institutionId", "sources"}, "registry")
    if document["schemaVersion"] != SCHEMA_VERSION:
        raise AcademicLiveSourceRegistryValidationError("unsupported academic source registry schemaVersion")
    if document["institutionId"] != INSTITUTION_ID:
        raise AcademicLiveSourceRegistryValidationError("institutionId must be kangwon.ac.kr")
    sources = document["sources"]
    if not isinstance(sources, list) or len(sources) != len(EXPECTED_SOURCES):
        raise AcademicLiveSourceRegistryValidationError("registry must contain exactly the two authorized academic sources")

    normalized: list[dict[str, str]] = []
    seen: set[str] = set()
    for source in sources:
        if not isinstance(source, Mapping):
            raise AcademicLiveSourceRegistryValidationError("source must be an object")
        _strict_keys(source, {"boardId", "academicScopeId", "listUrl"}, "source")
        board_id = source.get("boardId")
        if not isinstance(board_id, str):
            raise AcademicLiveSourceRegistryValidationError("source boardId must be a scalar string")
        if board_id not in EXPECTED_SOURCES or board_id in seen:
            raise AcademicLiveSourceRegistryValidationError("source boardId is not an authorized unique academic board")
        expected_scope, _ = EXPECTED_SOURCES[board_id]
        if source.get("academicScopeId") != expected_scope:
            raise AcademicLiveSourceRegistryValidationError("academicScopeId does not match board authority")
        normalized.append({
            "boardId": board_id,
            "academicScopeId": expected_scope,
            "listUrl": _official_https_url(source.get("listUrl"), board_id),
        })
        seen.add(board_id)
    if seen != set(EXPECTED_SOURCES):
        raise AcademicLiveSourceRegistryValidationError("registry source boards are incomplete")
    return {"schemaVersion": SCHEMA_VERSION, "institutionId": INSTITUTION_ID, "sources": normalized}


__all__ = [
    "AcademicLiveSourceRegistryValidationError",
    "EXPECTED_SOURCES",
    "INSTITUTION_ID",
    "SCHEMA_VERSION",
    "load_academic_live_source_registry",
]
