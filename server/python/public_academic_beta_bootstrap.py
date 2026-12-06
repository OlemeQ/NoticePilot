"""Startup bootstrap for the deterministic public academic beta."""
from __future__ import annotations

import os
import sys
import time
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class PublicAcademicBetaBootstrapResult:
    status: str
    migration_count: int
    seed_row_count: int
    spring_summer_ready: bool
    fall_winter_ready: bool


class PublicAcademicBetaBootstrapError(RuntimeError):
    def __init__(self, failure_code: str) -> None:
        super().__init__(failure_code)
        self.failure_code = failure_code


@dataclass(frozen=True)
class _FoundationApis:
    discover_postgres_migrations: Callable[..., object]
    migration_version_for_path: Callable[..., str]
    execute_migrations: Callable[..., dict[str, str]]
    seed_public_academic_beta: Callable[..., object]
    validate_public_academic_beta_seed_payload: Callable[..., dict[str, object]]
    PostgresAcademicCompanionStore: type
    evaluate_persisted_academic_eligibility: Callable[..., object]


def _connect_database(database_url: str) -> object:
    try:
        import psycopg

        return psycopg.connect(
            database_url,
            connect_timeout=5,
            application_name="noticepilot_public_academic_beta_bootstrap_v01",
        )
    except Exception as exc:
        raise PublicAcademicBetaBootstrapError(
            "database_unavailable"
        ) from exc


def _load_foundation_apis(root: Path) -> object:
    required = (
        root / "noticepilot_postgres_persistence.py",
        root / "noticepilot_public_academic_beta_seed.py",
        root / "persistence" / "postgres_academic_companion_store.py",
        root / "migrations" / "postgresql",
    )
    if any(not path.exists() for path in required):
        raise PublicAcademicBetaBootstrapError("configuration_invalid")
    root_text = str(root.resolve())
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    try:
        from noticepilot_postgres_persistence import (
            discover_postgres_migrations,
            execute_migrations,
            migration_version_for_path,
        )
        from noticepilot_public_academic_beta_seed import (
            seed_public_academic_beta,
            validate_public_academic_beta_seed_payload,
        )
        from persistence.persisted_academic_eligibility import (
            evaluate_persisted_academic_eligibility,
        )
        from persistence.postgres_academic_companion_store import (
            PostgresAcademicCompanionStore,
        )
    except Exception as exc:
        raise PublicAcademicBetaBootstrapError(
            "configuration_invalid"
        ) from exc
    return _FoundationApis(
        discover_postgres_migrations=discover_postgres_migrations,
        migration_version_for_path=migration_version_for_path,
        execute_migrations=execute_migrations,
        seed_public_academic_beta=seed_public_academic_beta,
        validate_public_academic_beta_seed_payload=(
            validate_public_academic_beta_seed_payload
        ),
        PostgresAcademicCompanionStore=PostgresAcademicCompanionStore,
        evaluate_persisted_academic_eligibility=(
            evaluate_persisted_academic_eligibility
        ),
    )


_LOCK_KEY = "noticepilot:public-academic-beta-bootstrap:v0.1"
_EXPECTED_MIGRATION_VERSIONS = (
    "0001_s29_initial",
    "0002_general_notice_s2_incremental_outcomes",
    "0003_academic_companion_atomic_activation",
    "0004_academic_direct_feed_companions",
    "0005_academic_direct_feed_registration",
    "0006_academic_live_source_observation",
    "0007_academic_parent_authority_resolution",
    "0008_academic_authority_activation_link",
    "0009_academic_qrs_direct_feed_integration",
    "0010_published_notice_calendar",
    "0011_published_notice_subscription",
    "0012_published_notice_campus_companion",
    "0013_published_notice_six_board_expansion",
    "0014_business_notice_source",
)
_FAILURE_CODES = frozenset(
    {
        "configuration_invalid",
        "database_unavailable",
        "bootstrap_lock_unavailable",
        "migration_integrity_failed",
        "seed_integrity_failed",
        "readiness_failed",
    }
)


def _acquire_bootstrap_lock(
    connection: object,
    *,
    timeout_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while True:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                (_LOCK_KEY,),
            )
            row = cursor.fetchone()
        if row is not None and row[0] is True:
            return
        if time.monotonic() >= deadline:
            raise PublicAcademicBetaBootstrapError("bootstrap_lock_unavailable")
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))


def _release_bootstrap_lock(connection: object) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_unlock(hashtextextended(%s, 0))",
            (_LOCK_KEY,),
        )


def _run_migration_gate(connection: object, root: Path, apis: object) -> int:
    try:
        migration_paths = apis.discover_postgres_migrations(root)
        versions = tuple(
            apis.migration_version_for_path(path)
            for path in migration_paths
        )
        if versions != _EXPECTED_MIGRATION_VERSIONS:
            raise PublicAcademicBetaBootstrapError("migration_integrity_failed")
        applied = apis.execute_migrations(connection, root)
        if tuple(applied) != _EXPECTED_MIGRATION_VERSIONS:
            raise PublicAcademicBetaBootstrapError("migration_integrity_failed")
        return len(applied)
    except PublicAcademicBetaBootstrapError:
        raise
    except Exception as exc:
        raise PublicAcademicBetaBootstrapError(
            "migration_integrity_failed"
        ) from exc


def _run_seed_gate(database_url: str, apis: object) -> object:
    try:
        result = apis.seed_public_academic_beta(database_url=database_url)
        if (
            result.operation_status not in {"seeded", "already_applied"}
            or result.seed_row_count != 10
            or result.academic_scope_id != "chuncheon_samcheok"
            or tuple(result.supported_campuses)
            != ("chuncheon", "samcheok", "dogye")
        ):
            raise PublicAcademicBetaBootstrapError("seed_integrity_failed")
        return result
    except PublicAcademicBetaBootstrapError:
        raise
    except Exception as exc:
        raise PublicAcademicBetaBootstrapError("seed_integrity_failed") from exc


def _verify_readiness_rows(
    rows: list[dict[str, object]],
    *,
    database_url: str,
    clock: Callable[[], datetime] | None,
    apis: object,
) -> tuple[bool, bool]:
    try:
        seed_rows = [
            row
            for row in rows
            if isinstance(row.get("source_notice_id"), str)
            and str(row["source_notice_id"]).startswith("acadparentsrc_")
        ]
        source_ids = [str(row["source_notice_id"]) for row in seed_rows]
        if len(seed_rows) != 10 or len(set(source_ids)) != 10:
            raise PublicAcademicBetaBootstrapError("readiness_failed")

        binding_ids: set[str] = set()
        event_ids: set[str] = set()
        revision_ids: set[str] = set()
        for row in seed_rows:
            apis.validate_public_academic_beta_seed_payload(
                row["source_payload"]
            )
            source_id = str(row["source_notice_id"])
            binding_source_id = row.get("binding_source_notice_id")
            binding_event_id = row.get("binding_event_id")
            head_event_id = row.get("head_event_id")
            active_revision_id = row.get("active_revision_id")
            activation_event_id = row.get("activation_event_id")
            activation_revision_id = row.get("activation_revision_id")
            if (
                binding_source_id != source_id
                or not isinstance(binding_event_id, str)
                or head_event_id != binding_event_id
                or not isinstance(active_revision_id, str)
                or activation_event_id != binding_event_id
                or activation_revision_id != active_revision_id
                or row.get("activation_generation") != row.get("head_generation")
                or row.get("academic_scope_id") != "chuncheon_samcheok"
                or row.get("subscription_bundle")
                not in {"spring_summer", "fall_winter", "both"}
            ):
                raise PublicAcademicBetaBootstrapError("readiness_failed")
            binding_ids.add(str(binding_source_id))
            event_ids.add(binding_event_id)
            revision_ids.add(active_revision_id)

        if not (
            len(binding_ids) == len(event_ids) == len(revision_ids) == 10
        ):
            raise PublicAcademicBetaBootstrapError("readiness_failed")

        now = (clock or (lambda: datetime.now(timezone.utc)))()
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise PublicAcademicBetaBootstrapError("readiness_failed")
        today = now.astimezone(ZoneInfo("Asia/Seoul")).date()
        store = apis.PostgresAcademicCompanionStore(database_url=database_url)
        future_counts = {"spring_summer": 0, "fall_winter": 0}
        for row in seed_rows:
            event_id = str(row["binding_event_id"])
            revision_id = str(row["active_revision_id"])
            context = store.load_active_context(event_id)
            event = context["calendarEvent"]
            revisions = context["revisions"]
            authorities = context["authorityRecords"]
            if (
                not isinstance(event, dict)
                or event.get("calendarEventId") != event_id
                or event.get("activeRevisionId") != revision_id
                or not isinstance(revisions, list)
                or len(revisions) != 1
                or revisions[0].get("calendarEventId") != event_id
                or revisions[0].get("revisionId") != revision_id
                or not isinstance(authorities, list)
                or len(authorities) != 1
            ):
                raise PublicAcademicBetaBootstrapError("readiness_failed")
            authority = authorities[0]
            if (
                authority.get("calendarEventId") != event_id
                or authority.get("calendarEventRevisionId") != revision_id
                or authority.get("reconciliationDomain")
                != "official_academic_calendar"
                or authority.get("reviewState") != "auto_confirmed"
                or authority.get("academicCalendarScopeId")
                != "chuncheon_samcheok"
                or context.get("headGeneration") != row.get("head_generation")
            ):
                raise PublicAcademicBetaBootstrapError("readiness_failed")
            decision = apis.evaluate_persisted_academic_eligibility(context)
            if (
                decision.get("eligible") is not True
                or decision.get("reason")
                != "eligible_active_revision_confirmed"
            ):
                raise PublicAcademicBetaBootstrapError("readiness_failed")
            projection = event.get("projection")
            if not isinstance(projection, dict):
                raise PublicAcademicBetaBootstrapError("readiness_failed")
            end_text = projection.get("normalizedEnd") or projection.get(
                "normalizedStart"
            )
            if not isinstance(end_text, str):
                raise PublicAcademicBetaBootstrapError("readiness_failed")
            end_date = date.fromisoformat(end_text)
            if end_date >= today:
                bundle = str(row["subscription_bundle"])
                if bundle in {"spring_summer", "both"}:
                    future_counts["spring_summer"] += 1
                if bundle in {"fall_winter", "both"}:
                    future_counts["fall_winter"] += 1
        if (
            future_counts["spring_summer"] < 1
            or future_counts["fall_winter"] < 1
        ):
            raise PublicAcademicBetaBootstrapError("readiness_failed")
        return True, True
    except PublicAcademicBetaBootstrapError:
        raise
    except Exception as exc:
        raise PublicAcademicBetaBootstrapError("readiness_failed") from exc


def _run_readiness_gate(
    connection: object,
    *,
    database_url: str,
    clock: Callable[[], datetime] | None,
    apis: object,
) -> tuple[bool, bool]:
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                  s.source_notice_id,
                  s.payload AS source_payload,
                  b.source_notice_id AS binding_source_notice_id,
                  b.calendar_event_id AS binding_event_id,
                  b.academic_scope_id,
                  b.subscription_bundle,
                  h.calendar_event_id AS head_event_id,
                  h.active_revision_id,
                  h.head_generation,
                  a.calendar_event_id AS activation_event_id,
                  a.revision_id AS activation_revision_id,
                  a.head_generation AS activation_generation
                FROM noticepilot.source_notice AS s
                LEFT JOIN noticepilot.academic_source_event_binding AS b
                  ON b.source_notice_id = s.source_notice_id
                LEFT JOIN noticepilot.academic_calendar_event_head AS h
                  ON h.calendar_event_id = b.calendar_event_id
                LEFT JOIN noticepilot.academic_calendar_event_activation AS a
                  ON a.calendar_event_id = h.calendar_event_id
                 AND a.revision_id = h.active_revision_id
                WHERE s.source_notice_id
                      LIKE 'acadparentsrc\\_%' ESCAPE '\\'
                ORDER BY s.source_notice_id
                """
            )
            columns = [description.name for description in cursor.description]
            rows = [
                dict(zip(columns, values, strict=True))
                for values in cursor.fetchall()
            ]
        return _verify_readiness_rows(
            rows,
            database_url=database_url,
            clock=clock,
            apis=apis,
        )
    except PublicAcademicBetaBootstrapError:
        raise
    except Exception as exc:
        raise PublicAcademicBetaBootstrapError("readiness_failed") from exc


def run_public_academic_beta_bootstrap(
    *,
    database_url: str,
    foundation_root: Path | None = None,
    clock: Callable[[], datetime] | None = None,
    lock_timeout_seconds: float = 5.0,
) -> PublicAcademicBetaBootstrapResult:
    if not isinstance(database_url, str) or not database_url.strip():
        raise PublicAcademicBetaBootstrapError("configuration_invalid")
    root = (
        Path(__file__).resolve().parents[2]
        / "packages"
        / "noticepilot-knu-crawler"
        if foundation_root is None
        else Path(foundation_root)
    )
    if not root.is_dir():
        raise PublicAcademicBetaBootstrapError("configuration_invalid")
    apis = _load_foundation_apis(root)
    connection = _connect_database(database_url)
    lock_acquired = False
    try:
        _acquire_bootstrap_lock(
            connection,
            timeout_seconds=lock_timeout_seconds,
        )
        lock_acquired = True
        migration_count = _run_migration_gate(connection, root, apis)
        seed_result = _run_seed_gate(database_url, apis)
        spring_ready, fall_ready = _run_readiness_gate(
            connection,
            database_url=database_url,
            clock=clock,
            apis=apis,
        )
        return PublicAcademicBetaBootstrapResult(
            status="ready",
            migration_count=migration_count,
            seed_row_count=seed_result.seed_row_count,
            spring_summer_ready=spring_ready,
            fall_winter_ready=fall_ready,
        )
    finally:
        if lock_acquired:
            try:
                _release_bootstrap_lock(connection)
            except Exception:
                pass
        connection.close()


def main() -> int:
    database_url = os.environ.get("NOTICEPILOT_ACADEMIC_DATABASE_URL")
    if not isinstance(database_url, str) or not database_url.strip():
        print(
            "public_academic_beta_bootstrap_failed:configuration_invalid",
            file=sys.stderr,
        )
        return 1
    try:
        result = run_public_academic_beta_bootstrap(database_url=database_url)
    except PublicAcademicBetaBootstrapError as exc:
        failure_code = (
            exc.failure_code
            if exc.failure_code in _FAILURE_CODES
            else "database_unavailable"
        )
        print(
            f"public_academic_beta_bootstrap_failed:{failure_code}",
            file=sys.stderr,
        )
        return 1
    except Exception:
        print(
            "public_academic_beta_bootstrap_failed:database_unavailable",
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            {
                "status": result.status,
                "migrationCount": result.migration_count,
                "seedRowCount": result.seed_row_count,
                "springSummerReady": result.spring_summer_ready,
                "fallWinterReady": result.fall_winter_ready,
            },
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
