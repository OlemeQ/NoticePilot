from __future__ import annotations

from dataclasses import dataclass, replace
import os
import unittest

from academic_postgres_test_support import (
    ROOT,
    clear_academic_qrs_test_state,
    postgres_test_enabled,
    require_safe_test_database,
)
from noticepilot_academic_authority_activation_adapter import (
    AcademicAuthorityActivationAdapter,
)
from noticepilot_academic_parent_matching import match_academic_capture_item
from noticepilot_academic_parent_schedule import load_academic_parent_schedule
from noticepilot_academic_term_bundle_policy import (
    load_academic_term_bundle_policy,
)
from noticepilot_postgres_persistence import execute_migrations
from noticepilot_qrs_direct_feed import load_qrs_direct_feed_records
from persistence.academic_live_source_store import (
    AcademicLiveSourceCaptureItem,
    AcademicLiveSourceCaptureRequest,
)
from persistence.academic_parent_authority_store import (
    AcademicAuthorityBindingRequest,
)
from persistence.postgres_academic_authority_activation_store import (
    AcademicAuthorityActivationInjectedFailure,
)
from persistence.postgres_academic_live_source_store import (
    PostgresAcademicLiveSourceStore,
)
from persistence.postgres_academic_parent_authority_store import (
    PostgresAcademicParentAuthorityStore,
)


PARENT = (
    ROOT
    / "configs"
    / "academic_parent_schedules"
    / "knu_2026_academic_calendar.v0.1.json"
)
TERM = ROOT / "configs" / "academic_term_bundle_policy.v0.1.json"


@dataclass(frozen=True)
class Feed:
    academic_scope_ids: tuple[str, ...] = ("chuncheon_samcheok",)
    subscription_bundles: tuple[str, ...] = ("fall_winter",)
    subscribed_at: str = "2026-07-27T00:00:00Z"


def capture_request(
    capture_id: str,
    *,
    board: str = "714",
    pst_sn: str = "991",
    title: str = "2학기 수강신청",
    start: str = "2026-08-12",
    end: str = "2026-08-14",
    safe_list_fallback: bool = False,
) -> AcademicLiveSourceCaptureRequest:
    scope = (
        "chuncheon_samcheok"
        if board == "714"
        else "gangneung_wonju"
    )
    list_url = f"https://www.kangwon.ac.kr/ko/bbs/{board}/list.do"
    detail_url = (
        f"https://www.kangwon.ac.kr/ko/bbs/{board}/detail.do?pstSn={pst_sn}"
    )
    return AcademicLiveSourceCaptureRequest(
        capture_id=capture_id,
        institution_id="kangwon.ac.kr",
        board_id=board,
        academic_scope_id=scope,
        requested_url=list_url,
        effective_url=list_url,
        fetched_at="2026-07-29T00:00:00Z",
        http_status=200,
        content_type="text/html",
        etag=None,
        last_modified=None,
        body_bytes=f"qrs-read-{capture_id}".encode(),
        parser_name="noticepilot_academic_schedule_source",
        parser_version="v0.1",
        source_items=(AcademicLiveSourceCaptureItem(
            pst_sn=pst_sn,
            source_url=list_url if safe_list_fallback else detail_url,
            source_ordinal=0,
            source_record={
                "pstSn": pst_sn,
                "ttl": title,
                "etc1Cn": start,
                "etc3Cn": end,
            },
        ),),
    )


@unittest.skipUnless(
    postgres_test_enabled(),
    "requires NOTICEPILOT_TEST_POSTGRES=true",
)
class PostgresQrsDirectFeedReadModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.database_url = os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
        cls.connection = psycopg.connect(cls.database_url)
        require_safe_test_database(cls.connection)
        execute_migrations(cls.connection, ROOT)
        cls.parent = load_academic_parent_schedule(PARENT)
        cls.term = load_academic_term_bundle_policy(TERM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def setUp(self) -> None:
        clear_academic_qrs_test_state(self.connection)
        self.parent_store = PostgresAcademicParentAuthorityStore(
            database_url=self.database_url
        )
        self.parent_store.seed_parent_authority(self.parent)

    def _binding(
        self,
        capture_id: str,
        *,
        board: str = "714",
        pst_sn: str = "991",
        title: str = "2학기 수강신청",
        start: str = "2026-08-12",
        end: str = "2026-08-14",
        review_only: bool = False,
        event_bundle_both: bool = False,
        safe_list_fallback: bool = False,
    ) -> str:
        capture = PostgresAcademicLiveSourceStore(
            database_url=self.database_url
        ).persist(capture_request(
            capture_id,
            board=board,
            pst_sn=pst_sn,
            title=title,
            start=start,
            end=end,
            safe_list_fallback=safe_list_fallback,
        ))
        item = self.parent_store.read_capture_items(capture.capture_row_id)[0]
        resolution = match_academic_capture_item(
            capture_item=item.to_matching_input(),
            parent_schedule=self.parent,
            term_bundle_policy=self.term,
        )
        if review_only:
            resolution = replace(
                resolution,
                status="live_correction_match",
                review_state="requires_review",
                auto_activation_eligible=False,
            )
        if event_bundle_both:
            resolution = replace(resolution, subscription_bundle="both")
        return self.parent_store.persist_binding(
            AcademicAuthorityBindingRequest(
                resolution=resolution,
                matching_policy_version=(
                    "noticepilot.academicParentMatching.v0.1"
                ),
                term_policy_version=(
                    "noticepilot.academicTermBundlePolicy.v0.1"
                ),
            )
        ).binding_id

    def _activate(self, binding_id: str, *, failure_point=None):
        return AcademicAuthorityActivationAdapter.from_database_url(
            self.database_url,
            failure_point=failure_point,
        ).activate(binding_id)

    def _load(self, feed=Feed()):
        return load_qrs_direct_feed_records(
            database_url=self.database_url,
            resolved_feed=feed,
        )

    def _counts(self):
        tables = (
            "academic_live_source_authority_binding",
            "academic_authority_event_identity",
            "academic_authority_source_link",
            "academic_calendar_event_activation",
            "academic_calendar_event_head",
            "academic_authority_activation_receipt",
            "feed_snapshot",
            "subscription_feed",
        )
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT " + ",".join(
                f"(SELECT count(*) FROM noticepilot.{table})"
                for table in tables
            ))
            return tuple(int(value) for value in cursor.fetchone())

    def test_714_approved_emits_one_chuncheon_samcheok_record(self):
        activation = self._activate(self._binding("qrs-read-714"))
        before = self._counts()
        records = self._load()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].event.calendar_event_id, activation.calendar_event_id)
        self.assertEqual(records[0].academic_scope_id, "chuncheon_samcheok")
        self.assertEqual(records[0].event.start_date, "2026-08-12")
        self.assertEqual(records[0].event.end_date, "2026-08-14")
        self.assertEqual(before, self._counts())

    def test_873_approved_emits_one_gangneung_wonju_record(self):
        activation = self._activate(self._binding(
            "qrs-read-873", board="873", pst_sn="873991",
        ))
        records = self._load(Feed(
            academic_scope_ids=("gangneung_wonju",),
        ))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].event.calendar_event_id, activation.calendar_event_id)
        self.assertEqual(records[0].academic_scope_id, "gangneung_wonju")

    def test_combined_scopes_emit_two_records(self):
        self._activate(self._binding("qrs-combined-714", pst_sn="714992"))
        self._activate(self._binding(
            "qrs-combined-873", board="873", pst_sn="873992",
        ))
        records = self._load(Feed(
            academic_scope_ids=(
                "chuncheon_samcheok",
                "gangneung_wonju",
            ),
        ))
        self.assertEqual(len(records), 2)
        self.assertEqual(
            {record.academic_scope_id for record in records},
            {"chuncheon_samcheok", "gangneung_wonju"},
        )

    def test_scope_mismatch_returns_zero(self):
        self._activate(self._binding("qrs-scope-mismatch"))
        self.assertEqual(
            self._load(Feed(academic_scope_ids=("gangneung_wonju",))),
            (),
        )

    def test_spring_summer_and_fall_winter_filters(self):
        self._activate(self._binding(
            "qrs-spring",
            pst_sn="101",
            title="1학기 수강신청",
            start="2026-02-23",
            end="2026-02-25",
        ))
        self._activate(self._binding("qrs-fall", pst_sn="102"))
        subscribed = "2026-01-01T00:00:00+09:00"
        spring = self._load(Feed(
            subscription_bundles=("spring_summer",),
            subscribed_at=subscribed,
        ))
        fall = self._load(Feed(
            subscription_bundles=("fall_winter",),
            subscribed_at=subscribed,
        ))
        self.assertEqual(len(spring), 1)
        self.assertEqual(spring[0].subscription_bundle, "spring_summer")
        self.assertEqual(len(fall), 1)
        self.assertEqual(fall[0].subscription_bundle, "fall_winter")

    def test_event_side_both_emits_once_for_one_selected_bundle(self):
        self._activate(self._binding(
            "qrs-event-both",
            event_bundle_both=True,
        ))
        records = self._load(Feed(
            subscription_bundles=("spring_summer",),
        ))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].subscription_bundle, "both")

    def test_activation_without_receipt_returns_zero(self):
        binding = self._binding("qrs-no-receipt")
        with self.assertRaises(AcademicAuthorityActivationInjectedFailure):
            self._activate(binding, failure_point="before_receipt_insert")
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM "
                "noticepilot.academic_calendar_event_activation"
            )
            self.assertEqual(cursor.fetchone()[0], 1)
            cursor.execute(
                "SELECT count(*) FROM "
                "noticepilot.academic_authority_activation_receipt"
            )
            self.assertEqual(cursor.fetchone()[0], 0)
        self.assertEqual(self._load(), ())

    def test_review_only_binding_returns_zero(self):
        self._binding("qrs-review-only", review_only=True)
        self.assertEqual(self._load(), ())

    def test_strict_extension_emits_only_latest_active_revision(self):
        first = self._activate(self._binding(
            "qrs-extension-first",
            pst_sn="201",
        ))
        second = self._activate(self._binding(
            "qrs-extension-second",
            pst_sn="202",
            end="2026-08-15",
        ))
        self.assertEqual(second.calendar_event_id, first.calendar_event_id)
        records = self._load()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].active_revision_id, second.active_revision_id)
        self.assertEqual(records[0].event.sequence, 1)
        self.assertEqual(records[0].event.end_date, "2026-08-15")

    def test_direct_plus_reused_receipt_emits_once(self):
        first = self._activate(self._binding(
            "qrs-reused-first",
            pst_sn="301",
        ))
        reused = self._activate(self._binding(
            "qrs-reused-second",
            pst_sn="302",
        ))
        self.assertEqual(reused.status, "reused")
        self.assertEqual(reused.active_revision_id, first.active_revision_id)
        records = self._load()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].active_revision_id, first.active_revision_id)

    def test_reused_fallback_receipt_can_follow_official_direct_receipt(self):
        first = self._activate(self._binding(
            "qrs-reused-official-first",
            pst_sn="401",
        ))
        reused = self._activate(self._binding(
            "qrs-reused-fallback-second",
            pst_sn="402",
            safe_list_fallback=True,
        ))
        self.assertEqual(reused.status, "reused")
        self.assertEqual(reused.active_revision_id, first.active_revision_id)
        records = self._load()
        self.assertEqual(len(records), 1)
        self.assertIn("detail.do?pstSn=401", records[0].event.canonical_source_url)

    def test_reused_official_receipt_can_follow_fallback_direct_receipt(self):
        first = self._activate(self._binding(
            "qrs-reused-fallback-first",
            pst_sn="403",
            safe_list_fallback=True,
        ))
        reused = self._activate(self._binding(
            "qrs-reused-official-second",
            pst_sn="404",
        ))
        self.assertEqual(reused.status, "reused")
        self.assertEqual(reused.active_revision_id, first.active_revision_id)
        records = self._load()
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0].event.canonical_source_url.endswith("/list.do"))

    def test_loader_has_zero_row_deltas_across_owned_and_feed_tables(self):
        self._activate(self._binding("qrs-zero-deltas"))
        before = self._counts()
        first = self._load()
        middle = self._counts()
        second = self._load()
        after = self._counts()
        self.assertEqual(len(first), 1)
        self.assertEqual(first, second)
        self.assertEqual(before, middle)
        self.assertEqual(middle, after)


if __name__ == "__main__":
    unittest.main()
