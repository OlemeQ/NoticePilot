from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from server.python import public_academic_beta_bootstrap as bootstrap


ROOT = Path(__file__).resolve().parents[3]
BOOTSTRAP = ROOT / "server" / "python" / "public_academic_beta_bootstrap.py"
FOUNDATION_ROOT = ROOT / "packages" / "noticepilot-knu-crawler"
EXPECTED_MIGRATIONS = (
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


class RecordingCursor:
    def __init__(self, connection: "RecordingConnection") -> None:
        self.connection = connection
        self.row = None

    def __enter__(self) -> "RecordingCursor":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> None:
        self.connection.sql.append((sql, parameters))
        if "pg_try_advisory_lock" in sql:
            acquired = self.connection.lock_results.pop(0)
            self.connection.lock_held = acquired
            self.row = (acquired,)
        elif "pg_advisory_unlock" in sql:
            self.row = (self.connection.lock_held,)
            self.connection.lock_held = False

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


class RecordingConnection:
    def __init__(self, lock_results: list[bool] | None = None) -> None:
        self.lock_results = list(lock_results or [True])
        self.lock_held = False
        self.closed = False
        self.sql: list[tuple[str, tuple[object, ...]]] = []

    def cursor(self) -> RecordingCursor:
        return RecordingCursor(self)

    def close(self) -> None:
        self.closed = True
        self.lock_held = False


def accepted_seed_result() -> SimpleNamespace:
    return SimpleNamespace(
        operation_status="seeded",
        seed_row_count=10,
        academic_scope_id="chuncheon_samcheok",
        supported_campuses=("chuncheon", "samcheok", "dogye"),
    )


class ContextStore:
    contexts: dict[str, dict[str, object]] = {}

    def __init__(self, **kwargs: object) -> None:
        del kwargs

    def load_active_context(self, event_id: str) -> dict[str, object]:
        return deepcopy(self.contexts[event_id])


def readiness_fixture() -> tuple[list[dict[str, object]], SimpleNamespace]:
    rows: list[dict[str, object]] = []
    contexts: dict[str, dict[str, object]] = {}
    for value in range(10):
        event_id = f"evt_{value:032x}"
        revision_id = f"evrev_{value:032x}"
        bundle = "spring_summer" if value < 5 else "fall_winter"
        rows.append(
            {
                "source_notice_id": f"acadparentsrc_{value:032x}",
                "source_payload": {"seedOrdinal": value},
                "binding_source_notice_id": f"acadparentsrc_{value:032x}",
                "binding_event_id": event_id,
                "academic_scope_id": "chuncheon_samcheok",
                "subscription_bundle": bundle,
                "head_event_id": event_id,
                "active_revision_id": revision_id,
                "head_generation": 1,
                "activation_event_id": event_id,
                "activation_revision_id": revision_id,
                "activation_generation": 1,
            }
        )
        contexts[event_id] = {
            "calendarEvent": {
                "calendarEventId": event_id,
                "activeRevisionId": revision_id,
                "projection": {
                    "normalizedStart": "2026-08-01",
                    "normalizedEnd": "2026-08-01",
                },
            },
            "revisions": [
                {
                    "calendarEventId": event_id,
                    "revisionId": revision_id,
                }
            ],
            "authorityRecords": [
                {
                    "calendarEventId": event_id,
                    "calendarEventRevisionId": revision_id,
                    "reconciliationDomain": "official_academic_calendar",
                    "reviewState": "auto_confirmed",
                    "academicCalendarScopeId": "chuncheon_samcheok",
                }
            ],
            "headGeneration": 1,
        }
    ContextStore.contexts = contexts
    apis = SimpleNamespace(
        validate_public_academic_beta_seed_payload=lambda payload: dict(payload),
        PostgresAcademicCompanionStore=ContextStore,
        evaluate_persisted_academic_eligibility=lambda context: {
            "eligible": True,
            "reason": "eligible_active_revision_confirmed",
        },
    )
    return rows, apis


def fixed_clock() -> datetime:
    return datetime(2026, 7, 30, 0, 0, tzinfo=timezone.utc)


class PublicAcademicBetaBootstrapCliTests(unittest.TestCase):
    def test_missing_database_environment_fails_before_connection(self) -> None:
        environment = os.environ.copy()
        environment.pop("NOTICEPILOT_ACADEMIC_DATABASE_URL", None)

        completed = subprocess.run(
            [sys.executable, "-B", str(BOOTSTRAP)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(
            completed.stderr,
            "public_academic_beta_bootstrap_failed:configuration_invalid\n",
        )


class PublicAcademicBetaBootstrapConfigurationTests(unittest.TestCase):
    def test_invalid_foundation_root_fails_before_database_mutation(self) -> None:
        missing_root = ROOT / "does-not-exist"

        with mock.patch.object(
            bootstrap,
            "_connect_database",
            create=True,
        ) as connect:
            with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
                bootstrap.run_public_academic_beta_bootstrap(
                    database_url="postgresql://redacted",
                    foundation_root=missing_root,
                )

        self.assertEqual(caught.exception.failure_code, "configuration_invalid")
        connect.assert_not_called()

    def test_blank_database_environment_fails_before_connection(self) -> None:
        environment = os.environ.copy()
        environment["NOTICEPILOT_ACADEMIC_DATABASE_URL"] = " \t "

        completed = subprocess.run(
            [sys.executable, "-B", str(BOOTSTRAP)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(
            completed.stderr,
            "public_academic_beta_bootstrap_failed:configuration_invalid\n",
        )


class PublicAcademicBetaBootstrapLockTests(unittest.TestCase):
    def test_session_lock_is_acquired_before_migration(self) -> None:
        connection = RecordingConnection()

        def migration_gate(*args: object, **kwargs: object) -> int:
            self.assertTrue(connection.lock_held)
            return 11

        with (
            mock.patch.object(bootstrap, "_connect_database", return_value=connection),
            mock.patch.object(bootstrap, "_load_foundation_apis", return_value=SimpleNamespace()),
            mock.patch.object(bootstrap, "_run_migration_gate", side_effect=migration_gate),
            mock.patch.object(bootstrap, "_run_seed_gate", return_value=accepted_seed_result()),
            mock.patch.object(bootstrap, "_run_readiness_gate", return_value=(True, True)),
        ):
            result = bootstrap.run_public_academic_beta_bootstrap(
                database_url="postgresql://redacted",
                foundation_root=FOUNDATION_ROOT,
            )

        self.assertEqual(result.migration_count, 12)

    def test_session_lock_remains_held_while_seed_runs(self) -> None:
        connection = RecordingConnection()

        def seed_gate(*args: object, **kwargs: object) -> SimpleNamespace:
            self.assertTrue(connection.lock_held)
            return accepted_seed_result()

        with (
            mock.patch.object(bootstrap, "_connect_database", return_value=connection),
            mock.patch.object(bootstrap, "_load_foundation_apis", return_value=SimpleNamespace()),
            mock.patch.object(bootstrap, "_run_migration_gate", return_value=11),
            mock.patch.object(bootstrap, "_run_seed_gate", side_effect=seed_gate) as seed,
            mock.patch.object(bootstrap, "_run_readiness_gate", return_value=(True, True)),
        ):
            bootstrap.run_public_academic_beta_bootstrap(
                database_url="postgresql://redacted",
                foundation_root=FOUNDATION_ROOT,
            )

        seed.assert_called_once()

    def test_session_lock_remains_held_while_readiness_runs(self) -> None:
        connection = RecordingConnection()

        def readiness_gate(*args: object, **kwargs: object) -> tuple[bool, bool]:
            self.assertTrue(connection.lock_held)
            return True, True

        with (
            mock.patch.object(bootstrap, "_connect_database", return_value=connection),
            mock.patch.object(bootstrap, "_load_foundation_apis", return_value=SimpleNamespace()),
            mock.patch.object(bootstrap, "_run_migration_gate", return_value=11),
            mock.patch.object(bootstrap, "_run_seed_gate", return_value=accepted_seed_result()),
            mock.patch.object(
                bootstrap,
                "_run_readiness_gate",
                side_effect=readiness_gate,
            ) as readiness,
        ):
            result = bootstrap.run_public_academic_beta_bootstrap(
                database_url="postgresql://redacted",
                foundation_root=FOUNDATION_ROOT,
            )

        readiness.assert_called_once()
        self.assertTrue(result.spring_summer_ready)
        self.assertTrue(result.fall_winter_ready)

    def test_session_lock_is_released_on_success(self) -> None:
        connection = RecordingConnection()

        with (
            mock.patch.object(bootstrap, "_connect_database", return_value=connection),
            mock.patch.object(bootstrap, "_load_foundation_apis", return_value=SimpleNamespace()),
            mock.patch.object(bootstrap, "_run_migration_gate", return_value=11),
            mock.patch.object(bootstrap, "_run_seed_gate", return_value=accepted_seed_result()),
            mock.patch.object(bootstrap, "_run_readiness_gate", return_value=(True, True)),
        ):
            bootstrap.run_public_academic_beta_bootstrap(
                database_url="postgresql://redacted",
                foundation_root=FOUNDATION_ROOT,
            )

        self.assertFalse(connection.lock_held)
        self.assertTrue(connection.closed)
        self.assertTrue(any("pg_advisory_unlock" in sql for sql, _ in connection.sql))

    def test_connection_close_releases_session_lock_on_failure(self) -> None:
        connection = RecordingConnection()

        with (
            mock.patch.object(bootstrap, "_connect_database", return_value=connection),
            mock.patch.object(bootstrap, "_load_foundation_apis", return_value=SimpleNamespace()),
            mock.patch.object(
                bootstrap,
                "_run_migration_gate",
                side_effect=bootstrap.PublicAcademicBetaBootstrapError(
                    "migration_integrity_failed"
                ),
            ),
        ):
            with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError):
                bootstrap.run_public_academic_beta_bootstrap(
                    database_url="postgresql://redacted",
                    foundation_root=FOUNDATION_ROOT,
                )

        self.assertTrue(connection.closed)
        self.assertFalse(connection.lock_held)

    def test_bounded_lock_contention_returns_public_failure_without_mutation(self) -> None:
        connection = RecordingConnection([False, False])
        migration = mock.Mock()

        with (
            mock.patch.object(
                bootstrap.time,
                "monotonic",
                side_effect=[10.0, 10.0, 10.05, 10.1],
            ),
            mock.patch.object(bootstrap.time, "sleep") as sleep,
        ):
            with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
                bootstrap._acquire_bootstrap_lock(
                    connection,
                    timeout_seconds=0.1,
                )

        self.assertEqual(caught.exception.failure_code, "bootstrap_lock_unavailable")
        self.assertLessEqual(sleep.call_args.args[0], 0.1)
        migration.assert_not_called()


class PublicAcademicBetaBootstrapMigrationTests(unittest.TestCase):
    @staticmethod
    def migration_paths(versions: tuple[str, ...]) -> list[Path]:
        return [Path(f"{version}.sql") for version in versions]

    def test_current_repository_migrations_pass_without_database_writes(self) -> None:
        real_apis = bootstrap._load_foundation_apis(FOUNDATION_ROOT)
        discovered = tuple(
            real_apis.migration_version_for_path(path)
            for path in real_apis.discover_postgres_migrations(FOUNDATION_ROOT)
        )
        execute_migrations = mock.Mock(
            return_value={version: "already_applied" for version in discovered}
        )
        apis = SimpleNamespace(
            discover_postgres_migrations=real_apis.discover_postgres_migrations,
            migration_version_for_path=real_apis.migration_version_for_path,
            execute_migrations=execute_migrations,
        )
        connection = object()

        result = bootstrap._run_migration_gate(
            connection,
            FOUNDATION_ROOT,
            apis,
        )

        self.assertEqual(result, len(EXPECTED_MIGRATIONS))
        execute_migrations.assert_called_once_with(connection, FOUNDATION_ROOT)

    def test_missing_required_migration_fails_closed(self) -> None:
        versions = EXPECTED_MIGRATIONS[:-1]
        apis = SimpleNamespace(
            discover_postgres_migrations=lambda root: self.migration_paths(versions),
            migration_version_for_path=lambda path: path.stem,
            execute_migrations=mock.Mock(),
        )

        with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
            bootstrap._run_migration_gate(object(), FOUNDATION_ROOT, apis)

        self.assertEqual(caught.exception.failure_code, "migration_integrity_failed")
        apis.execute_migrations.assert_not_called()

    def test_unexpected_migration_version_set_fails(self) -> None:
        versions = EXPECTED_MIGRATIONS[:-1] + ("0011_unexpected",)
        apis = SimpleNamespace(
            discover_postgres_migrations=lambda root: self.migration_paths(versions),
            migration_version_for_path=lambda path: path.stem,
            execute_migrations=mock.Mock(),
        )

        with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
            bootstrap._run_migration_gate(object(), FOUNDATION_ROOT, apis)

        self.assertEqual(caught.exception.failure_code, "migration_integrity_failed")
        apis.execute_migrations.assert_not_called()

    def test_checksum_mismatch_is_sanitized(self) -> None:
        versions = EXPECTED_MIGRATIONS
        apis = SimpleNamespace(
            discover_postgres_migrations=lambda root: self.migration_paths(versions),
            migration_version_for_path=lambda path: path.stem,
            execute_migrations=mock.Mock(
                side_effect=RuntimeError("checksum raw migration content")
            ),
        )

        with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
            bootstrap._run_migration_gate(object(), FOUNDATION_ROOT, apis)

        self.assertEqual(caught.exception.failure_code, "migration_integrity_failed")
        self.assertNotIn("checksum", str(caught.exception))

    def test_migration_failure_prevents_seed(self) -> None:
        connection = RecordingConnection()
        seed = mock.Mock()

        with (
            mock.patch.object(bootstrap, "_connect_database", return_value=connection),
            mock.patch.object(bootstrap, "_load_foundation_apis", return_value=SimpleNamespace()),
            mock.patch.object(
                bootstrap,
                "_run_migration_gate",
                side_effect=bootstrap.PublicAcademicBetaBootstrapError(
                    "migration_integrity_failed"
                ),
            ),
            mock.patch.object(bootstrap, "_run_seed_gate", seed),
        ):
            with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
                bootstrap.run_public_academic_beta_bootstrap(
                    database_url="postgresql://redacted",
                    foundation_root=FOUNDATION_ROOT,
                )

        self.assertEqual(caught.exception.failure_code, "migration_integrity_failed")
        seed.assert_not_called()


class PublicAcademicBetaBootstrapSeedTests(unittest.TestCase):
    def test_seeded_result_is_accepted(self) -> None:
        apis = SimpleNamespace(
            seed_public_academic_beta=mock.Mock(return_value=accepted_seed_result())
        )

        result = bootstrap._run_seed_gate("postgresql://redacted", apis)

        self.assertEqual(result.operation_status, "seeded")
        self.assertEqual(result.seed_row_count, 10)

    def test_already_applied_result_is_accepted(self) -> None:
        result_value = accepted_seed_result()
        result_value.operation_status = "already_applied"
        apis = SimpleNamespace(
            seed_public_academic_beta=mock.Mock(return_value=result_value)
        )

        result = bootstrap._run_seed_gate("postgresql://redacted", apis)

        self.assertEqual(result.operation_status, "already_applied")

    def test_unexpected_seed_row_count_is_rejected(self) -> None:
        result_value = accepted_seed_result()
        result_value.seed_row_count = 9
        apis = SimpleNamespace(
            seed_public_academic_beta=mock.Mock(return_value=result_value)
        )

        with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
            bootstrap._run_seed_gate("postgresql://redacted", apis)

        self.assertEqual(caught.exception.failure_code, "seed_integrity_failed")

    def test_unexpected_seed_scope_is_rejected(self) -> None:
        result_value = accepted_seed_result()
        result_value.academic_scope_id = "foreign_scope"
        apis = SimpleNamespace(
            seed_public_academic_beta=mock.Mock(return_value=result_value)
        )

        with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
            bootstrap._run_seed_gate("postgresql://redacted", apis)

        self.assertEqual(caught.exception.failure_code, "seed_integrity_failed")

    def test_unexpected_seed_campuses_are_rejected(self) -> None:
        result_value = accepted_seed_result()
        result_value.supported_campuses = ("chuncheon",)
        apis = SimpleNamespace(
            seed_public_academic_beta=mock.Mock(return_value=result_value)
        )

        with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
            bootstrap._run_seed_gate("postgresql://redacted", apis)

        self.assertEqual(caught.exception.failure_code, "seed_integrity_failed")

    def test_seed_conflict_is_sanitized(self) -> None:
        apis = SimpleNamespace(
            seed_public_academic_beta=mock.Mock(
                side_effect=RuntimeError("seed_identity_conflict source ID secret")
            )
        )

        with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
            bootstrap._run_seed_gate("postgresql://redacted", apis)

        self.assertEqual(caught.exception.failure_code, "seed_integrity_failed")
        self.assertNotIn("source ID", str(caught.exception))


class _PublicAcademicBetaBootstrapReadinessMixin:
    def assert_readiness_failure(
        self,
        rows: list[dict[str, object]],
        apis: SimpleNamespace,
    ) -> None:
        with self.assertRaises(bootstrap.PublicAcademicBetaBootstrapError) as caught:
            bootstrap._verify_readiness_rows(
                rows,
                database_url="postgresql://redacted",
                clock=fixed_clock,
                apis=apis,
            )
        self.assertEqual(caught.exception.failure_code, "readiness_failed")

    def test_seed_source_count_must_be_ten(self) -> None:
        rows, apis = readiness_fixture()
        self.assert_readiness_failure(rows[:9], apis)

    def test_seed_binding_count_must_be_ten(self) -> None:
        rows, apis = readiness_fixture()
        rows[0]["binding_source_notice_id"] = None
        self.assert_readiness_failure(rows, apis)

    def test_seed_event_head_count_must_be_ten(self) -> None:
        rows, apis = readiness_fixture()
        rows[0]["head_event_id"] = None
        self.assert_readiness_failure(rows, apis)

    def test_seed_active_revision_count_must_be_ten(self) -> None:
        rows, apis = readiness_fixture()
        rows[0]["activation_revision_id"] = None
        self.assert_readiness_failure(rows, apis)

    def test_review_required_seed_count_must_be_zero(self) -> None:
        rows, apis = readiness_fixture()
        event_id = str(rows[0]["binding_event_id"])
        ContextStore.contexts[event_id]["authorityRecords"][0]["reviewState"] = (
            "requires_review"
        )
        self.assert_readiness_failure(rows, apis)


class PublicAcademicBetaBootstrapOutputTests(unittest.TestCase):
    def test_success_emits_exact_one_line_compact_json(self) -> None:
        result = bootstrap.PublicAcademicBetaBootstrapResult(
            status="ready",
            migration_count=12,
            seed_row_count=10,
            spring_summer_ready=True,
            fall_winter_ready=True,
        )
        stdout = StringIO()
        stderr = StringIO()

        with (
            mock.patch.dict(
                os.environ,
                {"NOTICEPILOT_ACADEMIC_DATABASE_URL": "postgresql://redacted"},
            ),
            mock.patch.object(
                bootstrap,
                "run_public_academic_beta_bootstrap",
                return_value=result,
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            exit_code = bootstrap.main()

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            stdout.getvalue(),
            '{"status":"ready","migrationCount":11,"seedRowCount":10,'
            '"springSummerReady":true,"fallWinterReady":true}\n',
        )
        self.assertEqual(stderr.getvalue(), "")

    def test_success_stdout_contains_no_url_title_dsn_or_ids(self) -> None:
        result = bootstrap.PublicAcademicBetaBootstrapResult(
            status="ready",
            migration_count=12,
            seed_row_count=10,
            spring_summer_ready=True,
            fall_winter_ready=True,
        )
        stdout = StringIO()

        with (
            mock.patch.dict(
                os.environ,
                {
                    "NOTICEPILOT_ACADEMIC_DATABASE_URL":
                        "postgresql://user:secret@private/db"
                },
            ),
            mock.patch.object(
                bootstrap,
                "run_public_academic_beta_bootstrap",
                return_value=result,
            ),
            redirect_stdout(stdout),
        ):
            bootstrap.main()

        output = stdout.getvalue()
        for forbidden in ("postgresql", "secret", "title", "http", "evt_", "evrev_"):
            self.assertNotIn(forbidden, output)

    def test_failure_emits_sanitized_code_without_traceback_and_exits_nonzero(self) -> None:
        stdout = StringIO()
        stderr = StringIO()

        with (
            mock.patch.dict(
                os.environ,
                {"NOTICEPILOT_ACADEMIC_DATABASE_URL": "postgresql://redacted"},
            ),
            mock.patch.object(
                bootstrap,
                "run_public_academic_beta_bootstrap",
                side_effect=bootstrap.PublicAcademicBetaBootstrapError(
                    "seed_integrity_failed"
                ),
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            exit_code = bootstrap.main()

        self.assertNotEqual(exit_code, 0)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(),
            "public_academic_beta_bootstrap_failed:seed_integrity_failed\n",
        )
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_unexpected_database_failure_is_sanitized(self) -> None:
        stdout = StringIO()
        stderr = StringIO()

        with (
            mock.patch.dict(
                os.environ,
                {"NOTICEPILOT_ACADEMIC_DATABASE_URL": "postgresql://redacted"},
            ),
            mock.patch.object(
                bootstrap,
                "run_public_academic_beta_bootstrap",
                side_effect=RuntimeError("host secret SQLSTATE payload"),
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            exit_code = bootstrap.main()

        self.assertNotEqual(exit_code, 0)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(),
            "public_academic_beta_bootstrap_failed:database_unavailable\n",
        )


class PublicAcademicBetaBootstrapReadinessTests(
    _PublicAcademicBetaBootstrapReadinessMixin,
    unittest.TestCase,
):
    def test_spring_summer_future_eligible_count_must_be_positive(self) -> None:
        rows, apis = readiness_fixture()
        for row in rows[:5]:
            event_id = str(row["binding_event_id"])
            ContextStore.contexts[event_id]["calendarEvent"]["projection"][
                "normalizedEnd"
            ] = "2026-07-01"
        self.assert_readiness_failure(rows, apis)

    def test_fall_winter_future_eligible_count_must_be_positive(self) -> None:
        rows, apis = readiness_fixture()
        for row in rows[5:]:
            event_id = str(row["binding_event_id"])
            ContextStore.contexts[event_id]["calendarEvent"]["projection"][
                "normalizedEnd"
            ] = "2026-07-01"
        self.assert_readiness_failure(rows, apis)

    def test_foreign_non_seed_rows_do_not_affect_counts(self) -> None:
        rows, apis = readiness_fixture()
        foreign = deepcopy(rows[0])
        foreign["source_notice_id"] = "general_notice_foreign"
        foreign["binding_source_notice_id"] = "general_notice_foreign"
        rows.append(foreign)

        result = bootstrap._verify_readiness_rows(
            rows,
            database_url="postgresql://redacted",
            clock=fixed_clock,
            apis=apis,
        )

        self.assertEqual(result, (True, True))

    def test_seed_payload_must_pass_strict_validator(self) -> None:
        rows, apis = readiness_fixture()
        apis.validate_public_academic_beta_seed_payload = mock.Mock(
            side_effect=RuntimeError("payload contains secret")
        )
        self.assert_readiness_failure(rows, apis)

    def test_persisted_eligibility_must_be_eligible_and_confirmed(self) -> None:
        rows, apis = readiness_fixture()
        apis.evaluate_persisted_academic_eligibility = mock.Mock(
            return_value={"eligible": False, "reason": "requires_review"}
        )
        self.assert_readiness_failure(rows, apis)


def postgres_integration_enabled() -> bool:
    return (
        os.environ.get("NOTICEPILOT_TEST_POSTGRES") == "true"
        and bool(os.environ.get("NOTICEPILOT_ACADEMIC_DATABASE_URL"))
    )


@unittest.skipUnless(
    postgres_integration_enabled(),
    "requires NOTICEPILOT_TEST_POSTGRES=true",
)
class PublicAcademicBetaBootstrapPostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.database_url = os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
        cls.connection = psycopg.connect(cls.database_url)
        with cls.connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_setting('server_version_num')::integer"
            )
            cls.server_version = int(cursor.fetchone()[0])
        if cls.server_version // 10000 != 17:
            raise RuntimeError("PostgreSQL 17 is required")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute("DROP SCHEMA IF EXISTS noticepilot CASCADE")
        self.connection.commit()

    def persisted_counts(self) -> tuple[int, int, int, int, int]:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                  (SELECT count(*) FROM noticepilot.source_notice
                    WHERE source_notice_id LIKE 'acadparentsrc\\_%' ESCAPE '\\'),
                  (SELECT count(*) FROM noticepilot.academic_source_event_binding b
                    JOIN noticepilot.source_notice s USING (source_notice_id)
                    WHERE s.source_notice_id LIKE 'acadparentsrc\\_%' ESCAPE '\\'),
                  (SELECT count(*) FROM noticepilot.academic_calendar_event_head h
                    JOIN noticepilot.academic_source_event_binding b
                      ON b.calendar_event_id = h.calendar_event_id
                    JOIN noticepilot.source_notice s USING (source_notice_id)
                    WHERE s.source_notice_id LIKE 'acadparentsrc\\_%' ESCAPE '\\'),
                  (SELECT count(*) FROM noticepilot.academic_calendar_event_activation a
                    JOIN noticepilot.academic_calendar_event_head h
                      ON h.calendar_event_id = a.calendar_event_id
                     AND h.active_revision_id = a.revision_id
                    JOIN noticepilot.academic_source_event_binding b
                      ON b.calendar_event_id = h.calendar_event_id
                    JOIN noticepilot.source_notice s USING (source_notice_id)
                    WHERE s.source_notice_id LIKE 'acadparentsrc\\_%' ESCAPE '\\'),
                  (SELECT COALESCE(sum(source_revision), 0)
                     FROM noticepilot.source_notice
                    WHERE source_notice_id LIKE 'acadparentsrc\\_%' ESCAPE '\\')
                """
            )
            row = cursor.fetchone()
        return tuple(int(value) for value in row)

    def run_bootstrap(self, **kwargs: object) -> bootstrap.PublicAcademicBetaBootstrapResult:
        return bootstrap.run_public_academic_beta_bootstrap(
            database_url=self.database_url,
            clock=fixed_clock,
            **kwargs,
        )

    def test_scenario_a_fresh_database_is_ready(self) -> None:
        result = self.run_bootstrap()

        self.assertEqual(result.status, "ready")
        self.assertEqual(result.migration_count, len(EXPECTED_MIGRATIONS))
        self.assertEqual(result.seed_row_count, 10)
        self.assertEqual(self.persisted_counts()[:4], (10, 10, 10, 10))
        self.assertTrue(result.spring_summer_ready)
        self.assertTrue(result.fall_winter_ready)

    def test_scenario_b_identical_rerun_is_idempotent(self) -> None:
        self.run_bootstrap()
        before = self.persisted_counts()

        rerun = self.run_bootstrap()
        after = self.persisted_counts()

        self.assertEqual(rerun.status, "ready")
        self.assertEqual(after, before)

    def test_scenario_c_lock_contention_has_no_database_mutation(self) -> None:
        import psycopg

        contender = psycopg.connect(self.database_url)
        try:
            with contender.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_lock(hashtextextended(%s, 0))",
                    (bootstrap._LOCK_KEY,),
                )
            with self.assertRaises(
                bootstrap.PublicAcademicBetaBootstrapError
            ) as caught:
                self.run_bootstrap(lock_timeout_seconds=0.01)
            self.assertEqual(
                caught.exception.failure_code,
                "bootstrap_lock_unavailable",
            )
            with self.connection.cursor() as cursor:
                cursor.execute("SELECT to_regnamespace('noticepilot')")
                self.assertIsNone(cursor.fetchone()[0])
        finally:
            with contender.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s, 0))",
                    (bootstrap._LOCK_KEY,),
                )
            contender.close()

        self.assertEqual(self.run_bootstrap().status, "ready")

    def test_scenario_d_concurrent_invocations_leave_one_seed_set(self) -> None:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(self.run_bootstrap) for _ in range(2)]
            outcomes = [future.result() for future in futures]

        self.assertTrue(all(result.status == "ready" for result in outcomes))
        self.assertEqual(self.persisted_counts()[:4], (10, 10, 10, 10))
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*) - count(DISTINCT calendar_event_id),
                       count(*) - count(DISTINCT revision_id)
                FROM noticepilot.academic_calendar_event_activation
                """
            )
            self.assertEqual(cursor.fetchone(), (0, 0))

    def test_scenario_e_checksum_conflict_prevents_seed(self) -> None:
        self.run_bootstrap()
        real_apis = bootstrap._load_foundation_apis(FOUNDATION_ROOT)
        seed = mock.Mock(wraps=real_apis.seed_public_academic_beta)
        test_apis = SimpleNamespace(
            discover_postgres_migrations=real_apis.discover_postgres_migrations,
            migration_version_for_path=real_apis.migration_version_for_path,
            execute_migrations=real_apis.execute_migrations,
            seed_public_academic_beta=seed,
            validate_public_academic_beta_seed_payload=(
                real_apis.validate_public_academic_beta_seed_payload
            ),
            PostgresAcademicCompanionStore=real_apis.PostgresAcademicCompanionStore,
            evaluate_persisted_academic_eligibility=(
                real_apis.evaluate_persisted_academic_eligibility
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            copied_root = Path(temporary)
            copied_migrations = copied_root / "migrations" / "postgresql"
            shutil.copytree(
                FOUNDATION_ROOT / "migrations" / "postgresql",
                copied_migrations,
            )
            first = copied_migrations / "0001_s29_initial.sql"
            first.write_text(
                first.read_text(encoding="utf-8") + "\n-- test mismatch\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(
                    bootstrap,
                    "_load_foundation_apis",
                    return_value=test_apis,
                ),
                self.assertRaises(
                    bootstrap.PublicAcademicBetaBootstrapError
                ) as caught,
            ):
                self.run_bootstrap(foundation_root=copied_root)

        self.assertEqual(
            caught.exception.failure_code,
            "migration_integrity_failed",
        )
        seed.assert_not_called()

    def test_scenario_f_seed_conflict_is_fail_closed(self) -> None:
        self.run_bootstrap()
        before = self.persisted_counts()
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE noticepilot.academic_source_event_binding
                   SET projection_digest = %s
                 WHERE source_notice_id = (
                   SELECT min(source_notice_id)
                     FROM noticepilot.source_notice
                    WHERE source_notice_id LIKE 'acadparentsrc\\_%%' ESCAPE '\\'
                 )
                """,
                ("0" * 64,),
            )
        self.connection.commit()

        with self.assertRaises(
            bootstrap.PublicAcademicBetaBootstrapError
        ) as caught:
            self.run_bootstrap()

        self.assertEqual(caught.exception.failure_code, "seed_integrity_failed")
        after = self.persisted_counts()
        self.assertEqual(after[:4], before[:4])
        self.assertEqual(after[4], before[4])


if __name__ == "__main__":
    unittest.main()
