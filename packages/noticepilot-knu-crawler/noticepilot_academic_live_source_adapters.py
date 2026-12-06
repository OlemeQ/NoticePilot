"""Strict parsers for KNU's official 714 and 873 academic-calendar boards.

The calendar board is the authority for the displayed operational record.  The
approved 2026 academic-calendar PDF supplies only cohort membership; this
module never derives an academic year from a query partition or occurrence.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Mapping


PARENT_2026_DOCUMENT_SHA256 = "fda08ec20952def1617595f83aefa5c75cf34877a118939a4daf99d89625953e"
PARSER_VERSION = "task11-academic-schedule-source.v0.1"
_SCHEDULE_PUSH = re.compile(r"scheduleData\.push\(\s*(\{.*?\})\s*\)", re.DOTALL)
_JS_FIELD_START = re.compile(r"\s*([A-Za-z][A-Za-z0-9_]*)\s*:\s*")
_TITLE_ESCAPE_SUFFIX = ".replace(/'/g, " + '"' + "\\\\" + "'" + '")'
_SOURCE_CONFIG = {
    "714": ("kangwon:academic-calendar:714", "chuncheon_samcheok"),
    "873": ("kangwon:academic-calendar:873", "gangneung_wonju"),
}


class AcademicLiveSourceAdapterError(ValueError):
    """Raised before malformed or unsupported source input reaches persistence."""


@dataclass(frozen=True)
class AcademicYearCohortAuthority:
    academic_year: int
    parent_document_sha256: str

    def __post_init__(self) -> None:
        if self.academic_year != 2026:
            raise AcademicLiveSourceAdapterError("unsupported parent academic-year cohort")
        if self.parent_document_sha256 != PARENT_2026_DOCUMENT_SHA256:
            raise AcademicLiveSourceAdapterError("unverified parent academic-year authority")


@dataclass(frozen=True)
class AcademicLiveSourceRecord:
    source_registry_id: str
    source_item_id: str
    source_identity: str
    source_url: str
    academic_scope_id: str
    academic_year: int
    search_year: int
    title: str
    normalized_start: str
    normalized_end: str
    observed_at: str
    published_at: None
    parser_version: str
    content_hash: str
    authority_status: str
    publishable: bool
    subscription_bundle: None
    raw_source_item: Mapping[str, object]


@dataclass(frozen=True)
class AcademicLiveSourceParseFailure:
    source_item_id: str | None
    reason: str


@dataclass(frozen=True)
class AcademicLiveSourceParseBatch:
    records: tuple[AcademicLiveSourceRecord, ...]
    failures: tuple[AcademicLiveSourceParseFailure, ...]


def _require_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AcademicLiveSourceAdapterError(f"missing {label}")
    return value.strip()


def _normalize_date(value: object, label: str) -> str:
    text = _require_text(value, label)
    match = re.fullmatch(r"\s*(\d{4})\D+(\d{1,2})\D+(\d{1,2})\s*", text)
    if match is None:
        raise AcademicLiveSourceAdapterError(f"invalid {label}")
    try:
        parsed = date(*(int(part) for part in match.groups()))
    except ValueError as error:
        raise AcademicLiveSourceAdapterError(f"invalid {label}") from error
    return parsed.isoformat()


def _validate_observed_at(value: object) -> str:
    text = _require_text(value, "observed_at")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise AcademicLiveSourceAdapterError("invalid observed_at") from error
    if parsed.tzinfo is None:
        raise AcademicLiveSourceAdapterError("observed_at requires timezone")
    return text


def _parse_schedule_data(html: object) -> list[dict[str, object]]:
    if not isinstance(html, str) or not html:
        raise AcademicLiveSourceAdapterError("unknown response shape")
    matches = _SCHEDULE_PUSH.findall(html)
    if not matches:
        raise AcademicLiveSourceAdapterError("unknown response shape")
    records: list[dict[str, object]] = []
    for item in matches:
        try:
            decoded = json.loads(item)
        except json.JSONDecodeError:
            decoded = _parse_official_javascript_object(item)
        if not isinstance(decoded, dict):
            raise AcademicLiveSourceAdapterError("unknown scheduleData item shape")
        records.append(decoded)
    return records


def _decode_javascript_string(value: str) -> str:
    result: list[str] = []
    index = 0
    simple_escapes = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
    while index < len(value):
        character = value[index]
        if character != "\\":
            result.append(character)
            index += 1
            continue
        index += 1
        if index >= len(value):
            raise AcademicLiveSourceAdapterError("invalid javascript string escape")
        escaped = value[index]
        if escaped == "u":
            digits = value[index + 1:index + 5]
            if len(digits) != 4 or not re.fullmatch(r"[0-9A-Fa-f]{4}", digits):
                raise AcademicLiveSourceAdapterError("invalid javascript string escape")
            result.append(chr(int(digits, 16)))
            index += 5
            continue
        if escaped not in simple_escapes:
            raise AcademicLiveSourceAdapterError("invalid javascript string escape")
        result.append(simple_escapes[escaped])
        index += 1
    return "".join(result)


def _parse_official_javascript_object(value: str) -> dict[str, object]:
    if not value.startswith("{") or not value.endswith("}"):
        raise AcademicLiveSourceAdapterError("unknown scheduleData item shape")
    body = value[1:-1]
    position = 0
    decoded: dict[str, object] = {}
    while position < len(body):
        match = _JS_FIELD_START.match(body, position)
        if match is None or match.group(1) in decoded:
            raise AcademicLiveSourceAdapterError("unknown scheduleData item shape")
        key = match.group(1)
        position = match.end()
        if position >= len(body):
            raise AcademicLiveSourceAdapterError("unknown scheduleData item shape")
        if body[position] in {"'", '"'}:
            decoded[key], position = _read_javascript_string(body, position)
            if body.startswith(_TITLE_ESCAPE_SUFFIX, position):
                position += len(_TITLE_ESCAPE_SUFFIX)
        else:
            numeric = re.match(r"[0-9]+", body[position:])
            if numeric is None:
                raise AcademicLiveSourceAdapterError("unknown scheduleData item shape")
            decoded[key] = int(numeric.group(0))
            position += len(numeric.group(0))
        while position < len(body) and body[position].isspace():
            position += 1
        if position == len(body):
            break
        if body[position] != ",":
            raise AcademicLiveSourceAdapterError("unknown scheduleData item shape")
        position += 1
    if not decoded:
        raise AcademicLiveSourceAdapterError("unknown scheduleData item shape")
    return decoded


def _read_javascript_string(value: str, position: int) -> tuple[str, int]:
    quote = value[position]
    start = position + 1
    position = start
    while position < len(value):
        character = value[position]
        if character == "\\":
            position += 2
            continue
        if character == quote:
            return _decode_javascript_string(value[start:position]), position + 1
        position += 1
    raise AcademicLiveSourceAdapterError("unterminated javascript string")


def _source_item_id(value: object) -> str:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return str(value)
    text = _require_text(value, "source item identity")
    if not re.fullmatch(r"[0-9]+", text):
        raise AcademicLiveSourceAdapterError("invalid source item identity")
    return text


def _require_all_day_time(value: object, label: str) -> None:
    if _require_text(value, label) != "00:00":
        raise AcademicLiveSourceAdapterError("timed academic schedule records require an approved projection")


def _record_from_source_item(
    item: Mapping[str, object],
    *,
    board: str,
    search_year: int,
    parent_authority: AcademicYearCohortAuthority,
    observed_at: str,
) -> AcademicLiveSourceRecord:
    registry_id, scope_id = _SOURCE_CONFIG[board]
    source_item_id = _source_item_id(item.get("pstSn"))
    start = _normalize_date(item.get("etc1Cn"), "start date")
    _require_all_day_time(item.get("etc2Cn"), "start time")
    end = _normalize_date(item.get("etc3Cn"), "end date")
    _require_all_day_time(item.get("etc4Cn"), "end time")
    if end < start:
        raise AcademicLiveSourceAdapterError("end date precedes start date")
    title = _require_text(item.get("ttl"), "title")
    canonical_item = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return AcademicLiveSourceRecord(
        source_registry_id=registry_id,
        source_item_id=source_item_id,
        source_identity=f"kangwon:{board}:{source_item_id}",
        source_url=f"https://www.kangwon.ac.kr/ko/bbs/{board}/detail.do?pstSn={source_item_id}",
        academic_scope_id=scope_id,
        academic_year=parent_authority.academic_year,
        search_year=search_year,
        title=title,
        normalized_start=start,
        normalized_end=end,
        observed_at=observed_at,
        published_at=None,
        parser_version=PARSER_VERSION,
        content_hash=hashlib.sha256(canonical_item.encode("utf-8")).hexdigest(),
        authority_status="unresolved",
        publishable=False,
        subscription_bundle=None,
        raw_source_item=dict(item),
    )


def _validate_source_request(
    *,
    board: str,
    search_year: object,
    parent_authority: AcademicYearCohortAuthority,
    observed_at: object,
) -> tuple[int, str]:
    if board not in _SOURCE_CONFIG:
        raise AcademicLiveSourceAdapterError("unsupported academic-calendar board")
    if not isinstance(search_year, int) or isinstance(search_year, bool) or search_year < 2000 or search_year > 2100:
        raise AcademicLiveSourceAdapterError("invalid search_year")
    if not isinstance(parent_authority, AcademicYearCohortAuthority):
        raise AcademicLiveSourceAdapterError("missing parent academic-year authority")
    return search_year, _validate_observed_at(observed_at)


def _parse_source(
    html: object,
    *,
    board: str,
    search_year: object,
    parent_authority: AcademicYearCohortAuthority,
    observed_at: object,
) -> tuple[AcademicLiveSourceRecord, ...]:
    validated_search_year, validated_observed_at = _validate_source_request(
        board=board,
        search_year=search_year,
        parent_authority=parent_authority,
        observed_at=observed_at,
    )
    return tuple(
        _record_from_source_item(
            item,
            board=board,
            search_year=validated_search_year,
            parent_authority=parent_authority,
            observed_at=validated_observed_at,
        )
        for item in _parse_schedule_data(html)
    )


def _failure_source_item_id(item: Mapping[str, object]) -> str | None:
    try:
        return _source_item_id(item.get("pstSn"))
    except AcademicLiveSourceAdapterError:
        return None


def parse_academic_schedule_source_batch(
    html: object,
    *,
    board: object,
    search_year: object,
    parent_authority: AcademicYearCohortAuthority,
    observed_at: object,
) -> AcademicLiveSourceParseBatch:
    if board != "714" and board != "873":
        raise AcademicLiveSourceAdapterError("unsupported academic-calendar board")
    validated_search_year, validated_observed_at = _validate_source_request(
        board=board,
        search_year=search_year,
        parent_authority=parent_authority,
        observed_at=observed_at,
    )
    records: list[AcademicLiveSourceRecord] = []
    failures: list[AcademicLiveSourceParseFailure] = []
    for item in _parse_schedule_data(html):
        try:
            records.append(_record_from_source_item(
                item,
                board=board,
                search_year=validated_search_year,
                parent_authority=parent_authority,
                observed_at=validated_observed_at,
            ))
        except AcademicLiveSourceAdapterError:
            failures.append(AcademicLiveSourceParseFailure(
                _failure_source_item_id(item), "invalid_source_record",
            ))
    return AcademicLiveSourceParseBatch(tuple(records), tuple(failures))


def parse_board_714_schedule(
    html: object, *, search_year: object, parent_authority: AcademicYearCohortAuthority, observed_at: object,
) -> tuple[AcademicLiveSourceRecord, ...]:
    return _parse_source(html, board="714", search_year=search_year, parent_authority=parent_authority, observed_at=observed_at)


def parse_board_873_schedule(
    html: object, *, search_year: object, parent_authority: AcademicYearCohortAuthority, observed_at: object,
) -> tuple[AcademicLiveSourceRecord, ...]:
    return _parse_source(html, board="873", search_year=search_year, parent_authority=parent_authority, observed_at=observed_at)


def parse_academic_schedule_source(
    html: object,
    *,
    board: object,
    search_year: object,
    parent_authority: AcademicYearCohortAuthority,
    observed_at: object,
) -> tuple[AcademicLiveSourceRecord, ...]:
    if board == "714":
        return parse_board_714_schedule(html, search_year=search_year, parent_authority=parent_authority, observed_at=observed_at)
    if board == "873":
        return parse_board_873_schedule(html, search_year=search_year, parent_authority=parent_authority, observed_at=observed_at)
    raise AcademicLiveSourceAdapterError("unsupported academic-calendar board")


__all__ = [
    "AcademicLiveSourceAdapterError", "AcademicLiveSourceParseBatch", "AcademicLiveSourceParseFailure",
    "AcademicLiveSourceRecord", "AcademicYearCohortAuthority",
    "PARENT_2026_DOCUMENT_SHA256", "PARSER_VERSION", "parse_academic_schedule_source",
    "parse_academic_schedule_source_batch", "parse_board_714_schedule", "parse_board_873_schedule",
]
