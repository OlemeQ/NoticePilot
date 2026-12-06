from __future__ import annotations

import os
import threading
import unittest
from dataclasses import replace

from academic_postgres_test_support import (
    ROOT,
    clear_academic_runtime,
    clear_academic_qrs_test_state,
    postgres_test_enabled,
    require_safe_test_database,
)
from noticepilot_academic_authority_activation_adapter import (
    AcademicAuthorityActivationAdapter,
    AcademicAuthorityActivationRejectedError,
)
from noticepilot_academic_parent_matching import match_academic_capture_item
from noticepilot_academic_parent_schedule import load_academic_parent_schedule
from noticepilot_academic_term_bundle_policy import load_academic_term_bundle_policy
from noticepilot_postgres_persistence import execute_migrations
from persistence.academic_live_source_store import (
    AcademicLiveSourceCaptureItem,
    AcademicLiveSourceCaptureRequest,
)
from persistence.academic_parent_authority_store import AcademicAuthorityBindingRequest
from persistence.postgres_academic_authority_activation_store import (
    AcademicAuthorityActivationInjectedFailure,
    PostgresAcademicAuthorityActivationStore,
)
from persistence.academic_authority_activation_store import (
    AcademicAuthorityActivationConflictError,
    AcademicAuthorityReceiptRequest,
)
from persistence.postgres_academic_live_source_store import PostgresAcademicLiveSourceStore
from persistence.postgres_academic_parent_authority_store import PostgresAcademicParentAuthorityStore


PARENT = ROOT / "configs/academic_parent_schedules/knu_2026_academic_calendar.v0.1.json"
TERM = ROOT / "configs/academic_term_bundle_policy.v0.1.json"


def capture_request(capture_id: str, *, end: str = "2026-02-25"):
    return AcademicLiveSourceCaptureRequest(
        capture_id=capture_id,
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
        body_bytes=f"capture-{capture_id}".encode(),
        parser_name="noticepilot_academic_schedule_source",
        parser_version="v0.1",
        source_items=(AcademicLiveSourceCaptureItem(
            pst_sn="991",
            source_url="https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991",
            source_ordinal=0,
            source_record={
                "pstSn": "991",
                "ttl": "1학기 수강신청",
                "etc1Cn": "2026-02-23",
                "etc3Cn": end,
            },
        ),),
    )


@unittest.skipUnless(postgres_test_enabled(), "requires NOTICEPILOT_TEST_POSTGRES=true")
class PostgresAcademicAuthorityActivationStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.url = os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
        cls.connection = psycopg.connect(cls.url)
        require_safe_test_database(cls.connection)
        execute_migrations(cls.connection, ROOT)
        cls.parent = load_academic_parent_schedule(PARENT)
        cls.term = load_academic_term_bundle_policy(TERM)

    @classmethod
    def tearDownClass(cls):
        clear_academic_qrs_test_state(cls.connection)
        cls.connection.close()

    def setUp(self):
        with self.connection.cursor() as cursor:
            cursor.execute(
                "TRUNCATE noticepilot.academic_authority_activation_receipt, "
                "noticepilot.academic_authority_source_link, "
                "noticepilot.academic_authority_event_identity, "
                "noticepilot.academic_calendar_event_head, "
                "noticepilot.academic_calendar_event_activation, "
                "noticepilot.academic_live_source_authority_binding, "
                "noticepilot.academic_parent_schedule_row, "
                "noticepilot.academic_parent_document, "
                "noticepilot.academic_live_source_capture_item, "
                "noticepilot.academic_live_source_capture"
            )
        self.connection.commit()
        self.parent_store = PostgresAcademicParentAuthorityStore(database_url=self.url)
        self.parent_store.seed_parent_authority(self.parent)

    def tearDown(self):
        clear_academic_qrs_test_state(self.connection)

    def _binding(self, capture_id: str, *, end: str = "2026-02-25", status=None):
        capture = PostgresAcademicLiveSourceStore(database_url=self.url).persist(
            capture_request(capture_id, end=end)
        )
        item = self.parent_store.read_capture_items(capture.capture_row_id)[0]
        resolution = match_academic_capture_item(
            capture_item=item.to_matching_input(),
            parent_schedule=self.parent,
            term_bundle_policy=self.term,
        )
        if status is not None:
            resolution = replace(
                resolution,
                status=status,
                review_state="requires_review",
                auto_activation_eligible=False,
            )
        return self.parent_store.persist_binding(AcademicAuthorityBindingRequest(
            resolution=resolution,
            matching_policy_version="noticepilot.academicParentMatching.v0.1",
            term_policy_version="noticepilot.academicTermBundlePolicy.v0.1",
        )).binding_id

    def _adapter(self, *, failure_point=None):
        return AcademicAuthorityActivationAdapter.from_database_url(
            self.url, failure_point=failure_point
        )

    def _counts(self):
        tables = (
            "academic_authority_event_identity",
            "academic_authority_source_link",
            "academic_authority_activation_receipt",
            "academic_calendar_event_activation",
            "academic_calendar_event_head",
            "source_notice",
            "calendar_event_candidate",
            "calendar_event",
            "calendar_event_revision",
            "feed_snapshot",
        )
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT " + ",".join(
                f"(SELECT count(*) FROM noticepilot.{table})" for table in tables
            ))
            return tuple(int(value) for value in cursor.fetchone())

    def test_created_replay_and_source_link_precedes_activation_without_legacy_deltas(self):
        binding = self._binding("r1-created")
        result = self._adapter().activate(binding)
        replay = self._adapter().activate(binding)
        self.assertEqual(result.status, "created")
        self.assertEqual(replay.status, "already_applied")
        self.assertEqual(result.calendar_event_id, replay.calendar_event_id)
        counts = self._counts()
        self.assertEqual(counts[:5], (1, 1, 1, 1, 1))
        self.assertEqual(counts[5:], (0, 0, 0, 0, 0))
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT r.source_link_id, a.authority_payload->>'representativeSourceLinkId' "
                "FROM noticepilot.academic_authority_activation_receipt r "
                "JOIN noticepilot.academic_calendar_event_activation a "
                "ON a.revision_id=r.active_revision_id WHERE r.binding_id=%s",
                (binding,),
            )
            self.assertEqual(*cursor.fetchone())

    def test_clear_academic_runtime_removes_qrs_runtime_and_preserves_authority_evidence(self):
        binding = self._binding("r2-runtime-cleanup")
        self._adapter().activate(binding)
        clear_academic_runtime(self.connection)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT "
                "(SELECT count(*) FROM noticepilot.academic_authority_activation_receipt), "
                "(SELECT count(*) FROM noticepilot.academic_authority_source_link), "
                "(SELECT count(*) FROM noticepilot.academic_authority_event_identity), "
                "(SELECT count(*) FROM noticepilot.academic_calendar_event_head), "
                "(SELECT count(*) FROM noticepilot.academic_calendar_event_activation), "
                "(SELECT count(*) FROM noticepilot.academic_live_source_capture), "
                "(SELECT count(*) FROM noticepilot.academic_live_source_capture_item), "
                "(SELECT count(*) FROM noticepilot.academic_parent_document), "
                "(SELECT count(*) FROM noticepilot.academic_parent_schedule_row), "
                "(SELECT count(*) FROM noticepilot.academic_live_source_authority_binding)"
            )
            counts = cursor.fetchone()
        self.assertEqual(counts[:5], (0, 0, 0, 0, 0))
        self.assertTrue(all(value > 0 for value in counts[5:]))

    def test_review_only_binding_creates_no_qrs_or_activation_rows(self):
        binding = self._binding("r1-review", status="live_correction_match")
        before = self._counts()
        with self.assertRaises(AcademicAuthorityActivationRejectedError):
            self._adapter().activate(binding)
        self.assertEqual(before, self._counts())

    def test_identity_concurrency_issues_one_opaque_event_mapping(self):
        binding = self._binding("r1-concurrent")
        barrier = threading.Barrier(2)
        outcomes = []
        def run():
            barrier.wait()
            try:
                outcomes.append(self._adapter().activate(binding).calendar_event_id)
            except Exception as exc:
                outcomes.append(exc)
        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len({value for value in outcomes if isinstance(value, str)}), 1)
        self.assertFalse(any(isinstance(value, Exception) for value in outcomes), outcomes)
        self.assertRegex(outcomes[0], r"^evt_[0-9a-f]{32}$")

    def test_same_projection_new_binding_receipts_existing_revision_without_increment(self):
        first = self._adapter().activate(self._binding("r1-same-1"))
        second = self._adapter().activate(self._binding("r1-same-2"))
        self.assertEqual(second.status, "reused")
        self.assertEqual(first.active_revision_id, second.active_revision_id)
        self.assertEqual(second.head_generation, 1)
        self.assertEqual(self._counts()[:5], (1, 2, 2, 1, 1))

    def test_strict_extension_increments_sequence_and_uses_same_identity(self):
        first = self._adapter().activate(self._binding("r1-ext-1"))
        second = self._adapter().activate(self._binding("r1-ext-2", end="2026-02-26"))
        self.assertEqual(second.status, "activated")
        self.assertEqual(first.calendar_event_id, second.calendar_event_id)
        self.assertEqual(second.head_generation, 2)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT revision_payload->>'kind', revision_payload->>'sequence' "
                "FROM noticepilot.academic_calendar_event_activation "
                "WHERE revision_id=%s", (second.active_revision_id,)
            )
            self.assertEqual(cursor.fetchone(), ("extension", "1"))

    def test_receipt_failure_retry_reuses_committed_activation(self):
        binding = self._binding("r1-receipt-retry")
        with self.assertRaises(AcademicAuthorityActivationInjectedFailure):
            self._adapter(failure_point="before_receipt_insert").activate(binding)
        self.assertEqual(self._counts()[:5], (1, 1, 0, 1, 1))
        retry = self._adapter().activate(binding)
        self.assertEqual(retry.status, "reused")
        self.assertEqual(retry.head_generation, 1)
        self.assertEqual(self._counts()[:5], (1, 1, 1, 1, 1))

    def test_receipt_failure_retry_after_newer_head_completes_historical_receipt(self):
        initial = self._adapter().activate(self._binding("r1-history-initial"))
        stale_binding = self._binding("r1-history-stale", end="2026-02-26")
        with self.assertRaises(AcademicAuthorityActivationInjectedFailure):
            self._adapter(failure_point="before_receipt_insert").activate(stale_binding)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT active_revision_id, head_generation "
                "FROM noticepilot.academic_calendar_event_head "
                "WHERE calendar_event_id=%s", (initial.calendar_event_id,)
            )
            stale_revision, stale_generation = cursor.fetchone()
        self.assertEqual(stale_generation, 2)

        newest = self._adapter().activate(
            self._binding("r1-history-newest", end="2026-02-27")
        )
        self.assertEqual(newest.head_generation, 3)
        retry = self._adapter().activate(stale_binding)
        self.assertEqual(retry.active_revision_id, stale_revision)
        self.assertEqual(retry.head_generation, 2)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT active_revision_id, head_generation "
                "FROM noticepilot.academic_calendar_event_head "
                "WHERE calendar_event_id=%s", (initial.calendar_event_id,)
            )
            self.assertEqual(cursor.fetchone(), (
                newest.active_revision_id, 3,
            ))

    def test_database_rejects_cross_chain_source_links_and_receipts(self):
        first_binding = self._binding("r1-chain-first")
        self._adapter().activate(first_binding)
        second_binding = self._binding("r1-chain-second")
        self._adapter().activate(second_binding)
        third_binding = self._binding("r1-chain-third")
        with self.assertRaises(AcademicAuthorityActivationInjectedFailure):
            self._adapter(failure_point="before_receipt_insert").activate(third_binding)
        fourth_binding = self._binding("r1-chain-fourth")
        fifth_binding = self._binding("r1-chain-fifth")
        from psycopg.types.json import Jsonb
        from noticepilot_postgres_persistence import canonical_sha256
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT l.capture_item_id, l.event_identity_key,
                       l.calendar_event_id
                FROM noticepilot.academic_authority_source_link l
                WHERE l.binding_id=%s
                """, (first_binding,)
            )
            first_capture, identity_key, event_id = cursor.fetchone()
            cursor.execute(
                "SELECT source_link_id "
                "FROM noticepilot.academic_authority_source_link "
                "WHERE binding_id=%s", (second_binding,)
            )
            second_link = cursor.fetchone()[0]
            cursor.execute(
                "SELECT capture_item_id FROM "
                "noticepilot.academic_live_source_authority_binding "
                "WHERE binding_id=%s", (fifth_binding,)
            )
            fifth_capture = cursor.fetchone()[0]
            cursor.execute(
                "SELECT parent_row_id FROM noticepilot.academic_parent_schedule_row "
                "WHERE parent_row_id <> (SELECT parent_row_id FROM "
                "noticepilot.academic_authority_event_identity WHERE event_identity_key=%s) "
                "LIMIT 1", (identity_key,)
            )
            other_parent_row = cursor.fetchone()[0]
            cursor.execute(
                """
                SELECT h.active_revision_id, h.head_generation,
                       a.event_payload->'projection'
                FROM noticepilot.academic_calendar_event_head h
                JOIN noticepilot.academic_calendar_event_activation a
                  ON a.calendar_event_id=h.calendar_event_id
                 AND a.revision_id=h.active_revision_id
                WHERE h.calendar_event_id=%s
                """, (event_id,)
            )
            active_revision, active_generation, active_projection = cursor.fetchone()

        # A binding may never be paired with another binding's capture.
        with self.connection.cursor() as cursor:
            with self.assertRaises(Exception):
                cursor.execute(
                    """
                INSERT INTO noticepilot.academic_authority_source_link (
                  source_link_id,binding_id,event_identity_key,calendar_event_id,
                  capture_item_id,source_identity_key,observed_source_url,
                  representative_url,source_publication_status,evidence,
                  link_fingerprint_sha256,recorded_at
                )
                SELECT %s,%s,event_identity_key,calendar_event_id,%s,
                       source_identity_key,observed_source_url,representative_url,
                       source_publication_status,evidence,link_fingerprint_sha256,now()
                FROM noticepilot.academic_authority_source_link WHERE binding_id=%s
                    """,
                    (
                        "evsrc_" + "1" * 32,
                        fourth_binding,
                        first_capture,
                        first_binding,
                    ),
                )
        self.connection.rollback()

        # A valid identity key paired with a different valid event ID must not
        # be usable by a source link.
        with self.connection.transaction(), self.connection.cursor() as cursor:
            other_event = "evt_" + "4" * 32
            payload = {
                "institutionId": "kangwon.ac.kr",
                "academicYear": 2026,
                "parentRowId": other_parent_row,
                "academicScopeId": "chuncheon_samcheok",
            }
            other_identity = canonical_sha256(payload)
            cursor.execute(
                """
                INSERT INTO noticepilot.academic_authority_event_identity (
                  event_identity_key,institution_id,academic_year,parent_row_id,
                  academic_scope_id,calendar_event_id,identity_payload,
                  identity_fingerprint_sha256,issued_at
                ) VALUES (%s,'kangwon.ac.kr',2026,%s,'chuncheon_samcheok',
                          %s,%s,%s,now())
                """,
                (other_identity, other_parent_row, other_event, Jsonb(payload),
                 canonical_sha256(payload)),
            )
        # Use an unlinked binding so the identity-pair FK, rather than a
        # duplicate-binding constraint, is the rejecting boundary.
        with self.connection.cursor() as cursor:
            with self.assertRaises(Exception):
                cursor.execute(
                    """
                    INSERT INTO noticepilot.academic_authority_source_link (
                      source_link_id,binding_id,event_identity_key,
                      calendar_event_id,capture_item_id,source_identity_key,
                      observed_source_url,representative_url,
                      source_publication_status,evidence,
                      link_fingerprint_sha256,recorded_at
                    ) VALUES (
                      %s,%s,%s,%s,%s,'kangwon.ac.kr:714:991',
                      'https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991',
                      'https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991',
                      'published_official_url','{}'::jsonb,%s,now()
                    )
                    """,
                    (
                        "evsrc_" + "7" * 32,
                        fifth_binding,
                        identity_key,
                        other_event,
                        fifth_capture,
                        "8" * 64,
                    ),
                )
        self.connection.rollback()

        # Exact receipt JSON is valid, but a source link owned by another
        # binding cannot be reused in the receipt provenance chain.
        projection_fingerprint = canonical_sha256(dict(active_projection))
        cross_payload = {
            "bindingId": third_binding,
            "eventIdentityKey": identity_key,
            "calendarEventId": event_id,
            "sourceLinkId": second_link,
            "activeRevisionId": active_revision,
            "headGeneration": active_generation,
            "activationStatus": "reused",
            "projectionFingerprintSha256": projection_fingerprint,
        }
        with self.connection.cursor() as cursor:
            with self.assertRaises(Exception):
                cursor.execute(
                    """
                    INSERT INTO noticepilot.academic_authority_activation_receipt (
                      receipt_id,binding_id,event_identity_key,calendar_event_id,
                      source_link_id,active_revision_id,head_generation,
                      activation_status,projection_fingerprint_sha256,
                      receipt_payload,receipt_fingerprint_sha256,recorded_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,'reused',%s,%s,%s,now())
                    """,
                    (
                        "acadactrcpt_" + "2" * 32,
                        third_binding,
                        identity_key,
                        event_id,
                        second_link,
                        active_revision,
                        active_generation,
                        projection_fingerprint,
                        Jsonb(cross_payload),
                        canonical_sha256(cross_payload),
                    ),
                )
        self.connection.rollback()

    def test_database_and_reader_reject_forged_receipt_payload_chain(self):
        binding = self._binding("r1-forged-receipt")
        with self.assertRaises(AcademicAuthorityActivationInjectedFailure):
            self._adapter(failure_point="before_receipt_insert").activate(binding)
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT l.event_identity_key, l.calendar_event_id,
                       l.source_link_id, a.revision_id, a.head_generation,
                       a.event_payload->'projection'
                FROM noticepilot.academic_authority_source_link l
                JOIN noticepilot.academic_calendar_event_activation a
                  ON a.calendar_event_id=l.calendar_event_id
                 AND a.authority_payload->>'representativeSourceLinkId'
                     = l.source_link_id
                WHERE l.binding_id=%s
                """, (binding,)
            )
            (
                identity_key, event_id, source_link_id, revision_id,
                generation, projection,
            ) = cursor.fetchone()
        from noticepilot_postgres_persistence import canonical_sha256
        projection_fingerprint = canonical_sha256(dict(projection))
        payload = {
            "bindingId": binding,
            "eventIdentityKey": identity_key,
            "calendarEventId": event_id,
            "sourceLinkId": "evsrc_" + "f" * 32,
            "activeRevisionId": revision_id,
            "headGeneration": generation,
            "activationStatus": "created",
            "projectionFingerprintSha256": projection_fingerprint,
        }
        from psycopg.types.json import Jsonb
        with self.connection.cursor() as cursor:
            with self.assertRaises(Exception):
                cursor.execute(
                    """
                    INSERT INTO noticepilot.academic_authority_activation_receipt (
                      receipt_id,binding_id,event_identity_key,calendar_event_id,
                      source_link_id,active_revision_id,head_generation,
                      activation_status,projection_fingerprint_sha256,
                      receipt_payload,receipt_fingerprint_sha256,recorded_at
                    )
                    VALUES (%s,%s,%s,%s,%s,%s,%s,'created',%s,%s,%s,now())
                    """,
                    (
                        "acadactrcpt_" + "6" * 32,
                        binding,
                        identity_key,
                        event_id,
                        source_link_id,
                        revision_id,
                        generation,
                        projection_fingerprint,
                        Jsonb(payload),
                        canonical_sha256(payload),
                    ),
                )
        self.connection.rollback()
        result = self._adapter().activate(binding)
        store = PostgresAcademicAuthorityActivationStore(database_url=self.url)
        loaded = store.read_receipt(binding)
        self.assertEqual(loaded.active_revision_id, result.active_revision_id)

        # Simulate at-rest corruption with immutable triggers temporarily
        # bypassed; the application reader must still reject the forged digest.
        with self.connection.transaction(), self.connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            cursor.execute(
                "UPDATE noticepilot.academic_authority_activation_receipt "
                "SET receipt_fingerprint_sha256=%s WHERE binding_id=%s",
                ("0" * 64, binding),
            )
        from persistence.academic_authority_activation_store import (
            AcademicAuthorityActivationIntegrityError,
        )
        with self.assertRaises(AcademicAuthorityActivationIntegrityError):
            store.read_receipt(binding)

    def test_existing_receipt_replay_conflicts_on_every_forged_scalar(self):
        binding = self._binding("r1-receipt-replay-conflict")
        result = self._adapter().activate(binding)
        store = PostgresAcademicAuthorityActivationStore(database_url=self.url)
        receipt = store.read_receipt(binding)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT event_payload->'projection' "
                "FROM noticepilot.academic_calendar_event_activation "
                "WHERE revision_id=%s", (result.active_revision_id,)
            )
            projection = dict(cursor.fetchone()[0])
        request = AcademicAuthorityReceiptRequest(
            binding_id=binding,
            event_identity_key=receipt.event_identity_key,
            calendar_event_id=receipt.calendar_event_id,
            source_link_id=receipt.source_link_id,
            active_revision_id=receipt.active_revision_id,
            head_generation=receipt.head_generation,
            activation_status=receipt.activation_status,
            projection=projection,
        )
        from dataclasses import replace
        variations = (
            replace(request, event_identity_key="a" * 64),
            replace(request, source_link_id="evsrc_" + "b" * 32),
            replace(request, calendar_event_id="evt_" + "c" * 32),
            replace(request, active_revision_id="evrev_" + "d" * 32),
            replace(request, head_generation=request.head_generation + 1),
            replace(request, activation_status="reused"),
            replace(request, projection={**projection, "title": "forged"}),
        )
        for forged in variations:
            with self.subTest(forged=forged):
                with self.assertRaisesRegex(
                    AcademicAuthorityActivationConflictError,
                    "activation_receipt_conflict",
                ):
                    store.persist_receipt(forged)

    def test_public_adapter_rejects_relational_receipt_forged_against_activation(self):
        binding = self._binding("r1-public-receipt-integrity")
        self._adapter().activate(binding)
        from noticepilot_postgres_persistence import canonical_sha256
        from psycopg.types.json import Jsonb
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT event_identity_key,calendar_event_id,source_link_id,
                       active_revision_id,head_generation,activation_status,
                       projection_fingerprint_sha256
                FROM noticepilot.academic_authority_activation_receipt
                WHERE binding_id=%s
                """, (binding,)
            )
            (
                identity_key, event_id, source_link_id, revision_id,
                generation, status, projection_fingerprint,
            ) = cursor.fetchone()
        self.connection.commit()

        originals = {
            "headGeneration": generation,
            "activationStatus": status,
            "projectionFingerprintSha256": projection_fingerprint,
        }
        variations = (
            {**originals, "headGeneration": generation + 1},
            {**originals, "activationStatus": "activated"},
            {**originals, "projectionFingerprintSha256": "f" * 64},
        )
        for forged in variations:
            with self.subTest(forged=forged):
                payload = {
                    "bindingId": binding,
                    "eventIdentityKey": identity_key,
                    "calendarEventId": event_id,
                    "sourceLinkId": source_link_id,
                    "activeRevisionId": revision_id,
                    **forged,
                }
                with self.connection.transaction(), self.connection.cursor() as cursor:
                    cursor.execute("SET LOCAL session_replication_role = replica")
                    cursor.execute(
                        """
                        UPDATE noticepilot.academic_authority_activation_receipt
                        SET head_generation=%s,activation_status=%s,
                            projection_fingerprint_sha256=%s,
                            receipt_payload=%s,receipt_fingerprint_sha256=%s
                        WHERE binding_id=%s
                        """,
                        (
                            forged["headGeneration"],
                            forged["activationStatus"],
                            forged["projectionFingerprintSha256"],
                            Jsonb(payload),
                            canonical_sha256(payload),
                            binding,
                        ),
                    )
                from persistence.academic_authority_activation_store import (
                    AcademicAuthorityActivationIntegrityError,
                )
                with self.assertRaises(AcademicAuthorityActivationIntegrityError):
                    self._adapter().activate(binding)

                original_payload = {
                    "bindingId": binding,
                    "eventIdentityKey": identity_key,
                    "calendarEventId": event_id,
                    "sourceLinkId": source_link_id,
                    "activeRevisionId": revision_id,
                    **originals,
                }
                with self.connection.transaction(), self.connection.cursor() as cursor:
                    cursor.execute("SET LOCAL session_replication_role = replica")
                    cursor.execute(
                        """
                        UPDATE noticepilot.academic_authority_activation_receipt
                        SET head_generation=%s,activation_status=%s,
                            projection_fingerprint_sha256=%s,
                            receipt_payload=%s,receipt_fingerprint_sha256=%s
                        WHERE binding_id=%s
                        """,
                        (
                            generation, status, projection_fingerprint,
                            Jsonb(original_payload),
                            canonical_sha256(original_payload),
                            binding,
                        ),
                    )

    def test_public_adapter_rejects_direct_activation_forged_as_reused(self):
        binding = self._binding("r1-public-direct-as-reused")
        self._adapter().activate(binding)
        from noticepilot_postgres_persistence import canonical_sha256
        from psycopg.types.json import Jsonb
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT event_identity_key,calendar_event_id,source_link_id,
                       active_revision_id,head_generation,
                       projection_fingerprint_sha256
                FROM noticepilot.academic_authority_activation_receipt
                WHERE binding_id=%s
                """, (binding,)
            )
            (
                identity_key, event_id, source_link_id, revision_id,
                generation, projection_fingerprint,
            ) = cursor.fetchone()
        payload = {
            "bindingId": binding,
            "eventIdentityKey": identity_key,
            "calendarEventId": event_id,
            "sourceLinkId": source_link_id,
            "activeRevisionId": revision_id,
            "headGeneration": generation,
            "activationStatus": "reused",
            "projectionFingerprintSha256": projection_fingerprint,
        }
        with self.connection.transaction(), self.connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            cursor.execute(
                """
                UPDATE noticepilot.academic_authority_activation_receipt
                SET activation_status='reused',receipt_payload=%s,
                    receipt_fingerprint_sha256=%s
                WHERE binding_id=%s
                """,
                (Jsonb(payload), canonical_sha256(payload), binding),
            )
        self.connection.commit()

        from persistence.academic_authority_activation_store import (
            AcademicAuthorityActivationIntegrityError,
        )
        with self.assertRaises(AcademicAuthorityActivationIntegrityError):
            self._adapter().activate(binding)

    def test_all_qrs_tables_reject_update_delete_with_55000(self):
        binding = self._binding("r1-immutable")
        result = self._adapter().activate(binding)
        mutations = (
            ("UPDATE noticepilot.academic_authority_event_identity SET calendar_event_id=calendar_event_id WHERE calendar_event_id=%s", result.calendar_event_id),
            ("DELETE FROM noticepilot.academic_authority_source_link WHERE binding_id=%s", binding),
            ("UPDATE noticepilot.academic_authority_activation_receipt SET activation_status=activation_status WHERE binding_id=%s", binding),
        )
        for sql, value in mutations:
            with self.subTest(sql=sql):
                with self.connection.cursor() as cursor:
                    with self.assertRaises(Exception) as raised:
                        cursor.execute(sql, (value,))
                self.connection.rollback()
                self.assertEqual(getattr(raised.exception, "sqlstate", None), "55000")


if __name__ == "__main__":
    unittest.main()
