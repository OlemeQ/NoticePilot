from __future__ import annotations

import copy
import os
import threading
import unittest
from dataclasses import replace
from pathlib import Path

from academic_postgres_test_support import ROOT, postgres_test_enabled, require_safe_test_database
from noticepilot_academic_parent_matching import match_academic_capture_item
from noticepilot_academic_parent_schedule import load_academic_parent_schedule, parent_row_id
from noticepilot_academic_term_bundle_policy import load_academic_term_bundle_policy
from noticepilot_postgres_persistence import canonical_sha256, execute_migrations
from persistence.academic_live_source_store import (
    AcademicLiveSourceCaptureItem,
    AcademicLiveSourceCaptureRequest,
)
from persistence.academic_parent_authority_store import (
    AcademicAuthorityBindingRequest,
    AcademicParentAuthorityConflictError,
    AcademicParentAuthorityIntegrityError,
    academic_authority_binding_fingerprint,
)
from persistence.postgres_academic_live_source_store import PostgresAcademicLiveSourceStore
from persistence.postgres_academic_parent_authority_store import PostgresAcademicParentAuthorityStore


PARENT_SCHEDULE = ROOT / "configs" / "academic_parent_schedules" / "knu_2026_academic_calendar.v0.1.json"
TERM_POLICY = ROOT / "configs" / "academic_term_bundle_policy.v0.1.json"


def capture_request() -> AcademicLiveSourceCaptureRequest:
    return AcademicLiveSourceCaptureRequest(
        capture_id="q3-capture-714",
        institution_id="kangwon.ac.kr",
        board_id="714",
        academic_scope_id="chuncheon_samcheok",
        requested_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do",
        effective_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do",
        fetched_at="2026-07-29T00:00:00Z",
        http_status=200,
        content_type="text/html",
        etag=None,
        last_modified=None,
        body_bytes=b"q3 parent authority capture",
        parser_name="noticepilot_academic_schedule_source",
        parser_version="v0.1",
        source_items=(
            AcademicLiveSourceCaptureItem(
                pst_sn="991",
                source_url="https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991",
                source_ordinal=0,
                source_record={
                    "pstSn": "991",
                    "ttl": "1학기 수강신청",
                    "etc1Cn": "2026-02-23",
                    "etc3Cn": "2026-02-25",
                },
            ),
        ),
    )


@unittest.skipUnless(postgres_test_enabled(), "requires NOTICEPILOT_TEST_POSTGRES=true")
class PostgresAcademicParentAuthorityStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.database_url = os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
        cls.connection = psycopg.connect(cls.database_url)
        require_safe_test_database(cls.connection)
        execute_migrations(cls.connection, ROOT)
        cls.schedule = load_academic_parent_schedule(PARENT_SCHEDULE)
        cls.term_policy = load_academic_term_bundle_policy(TERM_POLICY)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute(
                "TRUNCATE noticepilot.academic_authority_activation_receipt, "
                "noticepilot.academic_authority_source_link, "
                "noticepilot.academic_authority_event_identity, "
                "noticepilot.academic_live_source_authority_binding, "
                "noticepilot.academic_parent_schedule_row, noticepilot.academic_parent_document, "
                "noticepilot.academic_live_source_capture_item, noticepilot.academic_live_source_capture"
            )
        self.connection.commit()

    def _store(self) -> PostgresAcademicParentAuthorityStore:
        return PostgresAcademicParentAuthorityStore(database_url=self.database_url)

    def _binding_request(self, *, result=None) -> AcademicAuthorityBindingRequest:
        if result is None:
            capture = PostgresAcademicLiveSourceStore(database_url=self.database_url).persist(capture_request())
            item = self._store().read_capture_items(capture.capture_row_id)[0]
            result = match_academic_capture_item(
                capture_item=item.to_matching_input(),
                parent_schedule=self.schedule,
                term_bundle_policy=self.term_policy,
            )
        return AcademicAuthorityBindingRequest(
            resolution=result,
            matching_policy_version="noticepilot.academicParentMatching.v0.1",
            term_policy_version="noticepilot.academicTermBundlePolicy.v0.1",
        )

    def _downstream_counts(self) -> tuple[int, ...]:
        tables = (
            "academic_calendar_event_activation",
            "academic_calendar_event_head",
            "academic_source_event_binding",
            "calendar_event",
            "calendar_event_revision",
            "feed_snapshot",
            "subscription_feed",
            "academic_direct_feed_registration",
        )
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT " + ", ".join(
                f"(SELECT count(*) FROM noticepilot.{table})" for table in tables
            ))
            return tuple(int(value) for value in cursor.fetchone())

    def test_parent_seed_and_binding_exact_replay_preserve_downstream_row_deltas(self) -> None:
        store = self._store()
        first_parent = store.seed_parent_authority(self.schedule)
        second_parent = store.seed_parent_authority(self.schedule)
        before = self._downstream_counts()
        request = self._binding_request()
        first = store.persist_binding(request)
        second = store.persist_binding(request)
        self.assertEqual(first_parent.status, "committed")
        self.assertEqual(second_parent.status, "already_applied")
        self.assertEqual(first.status, "committed")
        self.assertEqual(second.status, "already_applied")
        self.assertEqual(before, self._downstream_counts())
        loaded = store.read_binding(first.binding_id)
        self.assertEqual(loaded.binding_fingerprint_sha256, first.binding_fingerprint_sha256)
        self.assertEqual(loaded.operational_title, "1학기 수강신청")

    def test_same_binding_identity_changed_payload_conflicts(self) -> None:
        store = self._store()
        store.seed_parent_authority(self.schedule)
        request = self._binding_request()
        store.persist_binding(request)
        changed_result = replace(
            request.resolution,
            warnings=request.resolution.warnings + ("review_payload_changed",),
        )
        with self.assertRaises(AcademicParentAuthorityConflictError) as conflict:
            store.persist_binding(replace(request, resolution=changed_result))
        self.assertEqual(conflict.exception.reason, "authority_binding_identity_conflict")

    def test_parent_seed_changed_rows_conflict(self) -> None:
        store = self._store()
        store.seed_parent_authority(self.schedule)
        changed = copy.deepcopy(self.schedule)
        changed["rows"][0]["sourceText"] = "1학기 수강 신청"
        changed["rows"][0]["parentRowId"] = parent_row_id(
            changed["parentDocument"]["parentDocumentId"], changed["rows"][0]
        )
        material = {
            key: changed["rows"][0][key]
            for key in sorted(set(changed["rows"][0]) - {"parentRowId", "rowFingerprintSha256"})
        }
        changed["rows"][0]["rowFingerprintSha256"] = canonical_sha256(material)
        with self.assertRaises(AcademicParentAuthorityConflictError) as conflict:
            store.seed_parent_authority(changed)
        self.assertEqual(conflict.exception.reason, "parent_authority_identity_conflict")

    def test_all_three_tables_reject_update_and_delete(self) -> None:
        store = self._store()
        parent = store.seed_parent_authority(self.schedule)
        binding = store.persist_binding(self._binding_request())
        mutations = (
            ("UPDATE noticepilot.academic_parent_document SET title = 'changed' WHERE parent_document_id = %s", parent.parent_document_id),
            ("DELETE FROM noticepilot.academic_parent_schedule_row WHERE parent_document_id = %s", parent.parent_document_id),
            ("UPDATE noticepilot.academic_live_source_authority_binding SET operational_title = 'changed' WHERE binding_id = %s", binding.binding_id),
        )
        for sql, value in mutations:
            with self.subTest(sql=sql):
                with self.connection.cursor() as cursor:
                    with self.assertRaises(Exception) as mutation:
                        cursor.execute(sql, (value,))
                self.connection.rollback()
                self.assertEqual(getattr(mutation.exception, "sqlstate", None), "55000")

    def test_two_connection_binding_concurrency_is_serialized(self) -> None:
        store = self._store()
        store.seed_parent_authority(self.schedule)
        request = self._binding_request()
        outcomes: list[object] = []
        barrier = threading.Barrier(2)

        def run(value: AcademicAuthorityBindingRequest) -> None:
            barrier.wait()
            try:
                outcomes.append(self._store().persist_binding(value).status)
            except Exception as exc:
                outcomes.append(exc)

        threads = [threading.Thread(target=run, args=(request,)) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), ["already_applied", "committed"])

        with self.connection.cursor() as cursor:
            cursor.execute(
                "TRUNCATE noticepilot.academic_authority_activation_receipt, "
                "noticepilot.academic_authority_source_link, "
                "noticepilot.academic_authority_event_identity, "
                "noticepilot.academic_live_source_authority_binding"
            )
        self.connection.commit()
        outcomes.clear()
        changed = replace(
            request,
            resolution=replace(
                request.resolution,
                warnings=request.resolution.warnings + ("review_payload_changed",),
            ),
        )
        threads = [
            threading.Thread(target=run, args=(request,)),
            threading.Thread(target=run, args=(changed,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(value == "committed" for value in outcomes), 1)
        self.assertEqual(
            sum(
                isinstance(value, AcademicParentAuthorityConflictError)
                and value.reason == "authority_binding_identity_conflict"
                for value in outcomes
            ),
            1,
        )

    def test_binding_rejects_resolution_that_diverges_from_persisted_capture(self) -> None:
        store = self._store()
        store.seed_parent_authority(self.schedule)
        request = self._binding_request()
        changed = replace(
            request,
            resolution=replace(request.resolution, operational_end="2026-02-26"),
        )
        with self.assertRaises(AcademicParentAuthorityIntegrityError):
            store.persist_binding(changed)

    def test_all_rowless_resolution_statuses_persist_and_replay_review_only(self) -> None:
        store = self._store()
        store.seed_parent_authority(self.schedule)
        for index, status in enumerate((
            "unresolved",
            "ambiguous",
            "scope_conflict",
            "semantic_conflict",
            "insufficient_bundle_evidence",
        )):
            with self.subTest(status=status):
                capture = PostgresAcademicLiveSourceStore(
                    database_url=self.database_url,
                ).persist(
                    replace(
                        capture_request(),
                        capture_id=f"q3-rowless-{index}",
                        source_items=(
                            replace(
                                capture_request().source_items[0],
                                source_record={
                                    "pstSn": "991",
                                    "ttl": None,
                                    "etc1Cn": None,
                                    "etc3Cn": None,
                                },
                            ),
                        ),
                    )
                )
                item = store.read_capture_items(capture.capture_row_id)[0]
                resolution = replace(
                    match_academic_capture_item(
                        capture_item=item.to_matching_input(),
                        parent_schedule=self.schedule,
                        term_bundle_policy=self.term_policy,
                    ),
                    status=status,
                )
                request = AcademicAuthorityBindingRequest(
                    resolution=resolution,
                    matching_policy_version="noticepilot.academicParentMatching.v0.1",
                    term_policy_version="noticepilot.academicTermBundlePolicy.v0.1",
                    parent_document_id="knu-academic-calendar-2026",
                )
                first = store.persist_binding(request)
                second = store.persist_binding(request)
                loaded = store.read_binding(first.binding_id)
                self.assertEqual(
                    (first.status, second.status), ("committed", "already_applied"),
                )
                self.assertEqual(loaded.resolution_status, status)
                self.assertIsNone(loaded.parent_row_id)
                self.assertIsNone(loaded.academic_year)
                self.assertEqual(loaded.term_memberships, ())
                self.assertFalse(loaded.auto_activation_eligible)

    def test_database_rejects_parent_membership_year_mismatch(self) -> None:
        store = self._store()
        store.seed_parent_authority(self.schedule)
        request = self._binding_request()
        normalized = __import__(
            "persistence.academic_parent_authority_store",
            fromlist=["normalize_academic_authority_binding"],
        ).normalize_academic_authority_binding(request)
        with self.connection.cursor() as cursor:
            with self.assertRaises(Exception) as mismatch:
                cursor.execute(
                    """
                    INSERT INTO noticepilot.academic_live_source_authority_binding (
                      binding_id, capture_item_id, parent_document_id, parent_row_id,
                      resolution_status, academic_year, academic_scope_id, primary_term,
                      occurrence_term, occurrence_season, term_memberships,
                      subscription_bundle, operational_title, operational_start,
                      operational_end, resolution_review_state, auto_activation_eligible,
                      source_publication_status, representative_url,
                      matching_policy_version, term_policy_version, warning_codes,
                      evidence, binding_fingerprint_sha256, recorded_at
                    ) VALUES (
                      %s, %s, %s, %s, %s, 2027, %s, %s, %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now()
                    )
                    """,
                    (
                        normalized.binding_id, normalized.capture_item_id,
                        normalized.parent_document_id, normalized.parent_row_id,
                        normalized.resolution_status, normalized.academic_scope_id,
                        normalized.primary_term, normalized.occurrence_term,
                        normalized.occurrence_season,
                        __import__("psycopg").types.json.Jsonb(list(normalized.term_memberships)),
                        normalized.subscription_bundle, normalized.operational_title,
                        normalized.operational_start, normalized.operational_end,
                        normalized.resolution_review_state,
                        normalized.auto_activation_eligible,
                        normalized.source_publication_status,
                        normalized.representative_url,
                        normalized.matching_policy_version,
                        normalized.term_policy_version,
                        __import__("psycopg").types.json.Jsonb(list(normalized.warning_codes)),
                        __import__("psycopg").types.json.Jsonb(dict(normalized.evidence)),
                        normalized.binding_fingerprint_sha256,
                    ),
                )
        self.connection.rollback()
        self.assertEqual(getattr(mismatch.exception, "sqlstate", None), "23503")

    def test_read_binding_rejects_regex_valid_nondeterministic_id(self) -> None:
        store = self._store()
        store.seed_parent_authority(self.schedule)
        request = self._binding_request()
        normalized = __import__(
            "persistence.academic_parent_authority_store",
            fromlist=["normalize_academic_authority_binding"],
        ).normalize_academic_authority_binding(request)
        forged = replace(normalized, binding_id="acadauthbind_" + "f" * 32)
        forged = replace(
            forged,
            binding_fingerprint_sha256=academic_authority_binding_fingerprint(forged),
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO noticepilot.academic_live_source_authority_binding (
                  binding_id, capture_item_id, parent_document_id, parent_row_id,
                  resolution_status, academic_year, academic_scope_id, primary_term,
                  occurrence_term, occurrence_season, term_memberships,
                  subscription_bundle, operational_title, operational_start,
                  operational_end, resolution_review_state, auto_activation_eligible,
                  source_publication_status, representative_url,
                  matching_policy_version, term_policy_version, warning_codes,
                  evidence, binding_fingerprint_sha256, recorded_at
                ) VALUES (
                  %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                  %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now()
                )
                """,
                (
                    forged.binding_id, forged.capture_item_id,
                    forged.parent_document_id, forged.parent_row_id,
                    forged.resolution_status, forged.academic_year,
                    forged.academic_scope_id, forged.primary_term,
                    forged.occurrence_term, forged.occurrence_season,
                    __import__("psycopg").types.json.Jsonb(list(forged.term_memberships)),
                    forged.subscription_bundle, forged.operational_title,
                    forged.operational_start, forged.operational_end,
                    forged.resolution_review_state, forged.auto_activation_eligible,
                    forged.source_publication_status, forged.representative_url,
                    forged.matching_policy_version, forged.term_policy_version,
                    __import__("psycopg").types.json.Jsonb(list(forged.warning_codes)),
                    __import__("psycopg").types.json.Jsonb(dict(forged.evidence)),
                    forged.binding_fingerprint_sha256,
                ),
            )
        self.connection.commit()
        with self.assertRaises(AcademicParentAuthorityIntegrityError):
            store.read_binding(forged.binding_id)
