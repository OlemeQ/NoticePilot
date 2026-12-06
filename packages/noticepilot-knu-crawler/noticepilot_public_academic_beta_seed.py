"""Deterministic authority for the 2026 public academic beta seed."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from noticepilot_academic_live_source_registry import (
    AcademicLiveSourceRegistryValidationError,
    load_academic_live_source_registry,
)
from noticepilot_academic_parent_schedule import (
    AcademicParentScheduleValidationError,
    load_academic_parent_schedule,
)
from noticepilot_academic_term_bundle_policy import (
    AcademicTermBundlePolicyValidationError,
    evaluate_academic_term_bundle,
    load_academic_term_bundle_policy,
)
from noticepilot_existing_crawler_academic_adapter import ExistingCrawlerAcademicInput
from noticepilot_postgres_persistence import canonical_sha256


SEED_IDENTITY_SCHEMA_VERSION = "noticepilot.publicAcademicBetaSeedIdentity.v0.1"
SEED_RECORD_SCHEMA_VERSION = "noticepilot.publicAcademicBetaSeedRecord.v0.1"
ACADEMIC_SCOPE_ID = "chuncheon_samcheok"
SUPPORTED_CAMPUSES = ("chuncheon", "samcheok", "dogye")
EXPECTED_ORDINALS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 12)
ALLOWED_WARNINGS = frozenset(
    {"parent_document_global_scope", "next_calendar_year_continuation"}
)
ALLOWED_BUNDLES = frozenset({"spring_summer", "fall_winter"})
PAYLOAD_KEYS = frozenset(
    {
        "schemaVersion",
        "officialSchedulePageUrl",
        "parentDocument",
        "parentRowId",
        "row",
    }
)
PARENT_DOCUMENT_KEYS = frozenset(
    {
        "parentDocumentId",
        "institutionId",
        "academicYear",
        "title",
        "articleNo",
        "attachNo",
        "officialDownloadUrl",
        "sha256",
        "containsNextCalendarYearContinuation",
    }
)

_ROOT = Path(__file__).resolve().parent
_DEFAULT_REGISTRY = _ROOT / "configs" / "academic_live_source_registry.v0.1.json"
_DEFAULT_SCHEDULE = (
    _ROOT
    / "configs"
    / "academic_parent_schedules"
    / "knu_2026_academic_calendar.v0.1.json"
)
_DEFAULT_TERM_POLICY = _ROOT / "configs" / "academic_term_bundle_policy.v0.1.json"


class PublicAcademicBetaSeedError(RuntimeError):
    """The fixed public-beta authority cannot be seeded safely."""


@dataclass(frozen=True)
class PublicAcademicBetaSeedResult:
    operation_status: str
    seed_row_count: int
    seeded_count: int
    already_applied_count: int
    academic_scope_id: str = ACADEMIC_SCOPE_ID
    supported_campuses: tuple[str, ...] = SUPPORTED_CAMPUSES


def _fail(operation_status: str) -> None:
    raise PublicAcademicBetaSeedError(operation_status)


def _observed_at(value: str | None) -> str:
    raw = datetime.now(timezone.utc).isoformat() if value is None else value
    if not isinstance(raw, str):
        _fail("seed_payload_contract_invalid")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        _fail("seed_payload_contract_invalid")
    if parsed.tzinfo is None:
        _fail("seed_payload_contract_invalid")
    return raw


def validate_public_academic_beta_seed_payload(
    value: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the one canonical nested seed provenance representation."""
    official_schedule_page_url = resolve_public_academic_beta_schedule_page()
    if not isinstance(value, Mapping) or set(value) != PAYLOAD_KEYS:
        _fail("seed_payload_contract_invalid")
    parent = value.get("parentDocument")
    row = value.get("row")
    if (
        value.get("schemaVersion") != SEED_RECORD_SCHEMA_VERSION
        or value.get("officialSchedulePageUrl") != official_schedule_page_url
        or not isinstance(parent, Mapping)
        or set(parent) != PARENT_DOCUMENT_KEYS
        or not isinstance(row, Mapping)
        or value.get("parentRowId") != row.get("parentRowId")
    ):
        _fail("seed_payload_contract_invalid")
    try:
        validated = load_academic_parent_schedule(
            {
                "schemaVersion": "noticepilot.academicParentSchedule.v0.1",
                "parentDocument": dict(parent),
                "rows": [dict(row)],
            }
        )
    except AcademicParentScheduleValidationError:
        _fail("seed_payload_contract_invalid")
    return {
        "schemaVersion": SEED_RECORD_SCHEMA_VERSION,
        "officialSchedulePageUrl": official_schedule_page_url,
        "parentDocument": validated["parentDocument"],
        "parentRowId": validated["rows"][0]["parentRowId"],
        "row": validated["rows"][0],
    }


def resolve_public_academic_beta_schedule_page(
    registry: Path | Mapping[str, Any] = _DEFAULT_REGISTRY,
) -> str:
    """Resolve the sole board-714 representative URL from the strict registry."""
    try:
        validated = load_academic_live_source_registry(registry)
    except AcademicLiveSourceRegistryValidationError:
        _fail("seed_authority_invalid")
    matches = [
        source
        for source in validated["sources"]
        if source["boardId"] == "714"
        and source["academicScopeId"] == ACADEMIC_SCOPE_ID
    ]
    if len(matches) != 1:
        _fail("seed_authority_invalid")
    return matches[0]["listUrl"]


def build_public_academic_beta_seed_inputs(
    *,
    registry: Path | Mapping[str, Any] = _DEFAULT_REGISTRY,
    schedule: Path | Mapping[str, Any] = _DEFAULT_SCHEDULE,
    term_policy: Path | Mapping[str, Any] = _DEFAULT_TERM_POLICY,
    observed_at: str | None = None,
) -> tuple[ExistingCrawlerAcademicInput, ...]:
    """Build all validated seed inputs without performing database mutation."""
    official_page = resolve_public_academic_beta_schedule_page(registry)
    try:
        parent_schedule = load_academic_parent_schedule(schedule)
        policy = load_academic_term_bundle_policy(term_policy)
    except (
        AcademicParentScheduleValidationError,
        AcademicTermBundlePolicyValidationError,
    ):
        _fail("seed_payload_contract_invalid")

    selected: list[tuple[dict[str, Any], str]] = []
    for row in parent_schedule["rows"]:
        matching_rules = [
            rule
            for rule in policy["rules"]
            if rule["semanticEventCode"] == row["semanticEventCode"]
            and rule["academicPhase"] == row["academicPhase"]
        ]
        if len(matching_rules) != 1:
            continue
        resolution = evaluate_academic_term_bundle(policy, row)
        warnings = row["warningCodes"]
        if (
            resolution.get("status") != "resolved"
            or resolution.get("requiresReview") is not False
            or resolution.get("subscriptionBundle") not in ALLOWED_BUNDLES
            or not set(warnings) <= ALLOWED_WARNINGS
        ):
            continue
        selected.append((row, str(resolution["subscriptionBundle"])))

    if tuple(row["sourceOrdinal"] for row, _bundle in selected) != EXPECTED_ORDINALS:
        _fail("seed_payload_contract_invalid")

    timestamp = _observed_at(observed_at)
    parent = parent_schedule["parentDocument"]
    inputs: list[ExistingCrawlerAcademicInput] = []
    for row, bundle in selected:
        identity_material = {
            "schemaVersion": SEED_IDENTITY_SCHEMA_VERSION,
            "parentDocumentId": parent["parentDocumentId"],
            "parentRowId": row["parentRowId"],
        }
        identity_digest = canonical_sha256(identity_material)
        payload = validate_public_academic_beta_seed_payload(
            {
                "schemaVersion": SEED_RECORD_SCHEMA_VERSION,
                "officialSchedulePageUrl": official_page,
                "parentDocument": dict(parent),
                "parentRowId": row["parentRowId"],
                "row": dict(row),
            }
        )
        projection = {
            "id": f"acadparentcand_{identity_digest[:32]}",
            "title": row["normalizedTitle"],
            "normalizedStart": row["normalizedStart"],
            "normalizedEnd": row["normalizedEnd"],
            "isAllDay": True,
            "eventType": "academic_schedule",
            "targetActor": "student",
            "sourceUrl": official_page,
            "description": "강원대학교 2026학년도 학사력",
        }
        inputs.append(
            ExistingCrawlerAcademicInput(
                source_notice_id=f"acadparentsrc_{identity_digest[:32]}",
                source_post_id=row["parentRowId"],
                title=row["normalizedTitle"],
                source_url=official_page,
                published_at=None,
                observed_at=timestamp,
                content_hash=row["rowFingerprintSha256"],
                academic_scope_id=ACADEMIC_SCOPE_ID,
                subscription_bundle=bundle,
                event_projection=projection,
                source_payload=payload,
                projection_digest=canonical_sha256(projection),
            )
        )
    return tuple(inputs)


def seed_public_academic_beta(
    *,
    database_url: str,
    registry: Path | Mapping[str, Any] = _DEFAULT_REGISTRY,
    schedule: Path | Mapping[str, Any] = _DEFAULT_SCHEDULE,
    term_policy: Path | Mapping[str, Any] = _DEFAULT_TERM_POLICY,
    observed_at: str | None = None,
) -> PublicAcademicBetaSeedResult:
    """Validate the complete seed authority, then persist it behind one gate."""
    values = build_public_academic_beta_seed_inputs(
        registry=registry,
        schedule=schedule,
        term_policy=term_policy,
        observed_at=observed_at,
    )
    from noticepilot_postgres_direct_feed import (
        persist_public_academic_beta_seed_inputs,
    )

    persisted = persist_public_academic_beta_seed_inputs(
        values,
        database_url=database_url,
    )
    seeded_count = persisted.seeded_count
    already_applied_count = persisted.already_applied_count
    return PublicAcademicBetaSeedResult(
        operation_status=(
            "already_applied" if already_applied_count == len(values) else "seeded"
        ),
        seed_row_count=len(values),
        seeded_count=seeded_count,
        already_applied_count=already_applied_count,
    )


__all__ = [
    "ACADEMIC_SCOPE_ID",
    "EXPECTED_ORDINALS",
    "PublicAcademicBetaSeedError",
    "PublicAcademicBetaSeedResult",
    "SUPPORTED_CAMPUSES",
    "build_public_academic_beta_seed_inputs",
    "resolve_public_academic_beta_schedule_page",
    "seed_public_academic_beta",
    "validate_public_academic_beta_seed_payload",
]
