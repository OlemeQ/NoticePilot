from __future__ import annotations

import json
import os
import unittest
from dataclasses import replace
from hashlib import sha256
from unittest.mock import patch

from academic_postgres_test_support import (
    ROOT,
    clear_academic_qrs_test_state,
    postgres_test_enabled,
    require_safe_test_database,
)
from noticepilot_academic_authority_activation_adapter import (
    AcademicAuthorityActivationAdapter,
)
from noticepilot_existing_crawler_academic_adapter import (
    adapt_existing_crawler_output,
)
from noticepilot_academic_parent_matching import match_academic_capture_item
from noticepilot_academic_parent_schedule import load_academic_parent_schedule
from noticepilot_academic_term_bundle_policy import (
    load_academic_term_bundle_policy,
)
from noticepilot_postgres_direct_feed import (
    DirectFeedIntegrityError,
    DirectFeedUnavailableError,
    ResolvedDirectFeed,
    persist_existing_crawler_academic_input,
    provision_direct_feed,
    render_direct_feed,
)
from noticepilot_postgres_persistence import execute_migrations
from noticepilot_direct_feed_merge import (
    DirectFeedMergeIntegrityError,
    DirectFeedMergeUnavailableError,
)
from noticepilot_qrs_direct_feed import (
    QrsDirectFeedIntegrityError,
    QrsDirectFeedUnavailableError,
)
from persistence.academic_live_source_store import (
    AcademicLiveSourceCaptureItem,
    AcademicLiveSourceCaptureRequest,
)
from persistence.academic_parent_authority_store import (
    AcademicAuthorityBindingRequest,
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
PROFILES = ROOT / "configs" / "noticepilot_default_subscription_profiles.v0.1.json"


def _profile(*campuses: str) -> dict[str, object]:
    profile = json.loads(PROFILES.read_text(encoding="utf-8"))["profiles"][0]
    profile["campusSelection"]["selectedCampuses"] = list(campuses)
    profile["campusSelection"]["includeAllCampusEvents"] = False
    profile["campusSelection"]["includeUnknownCampusEvents"] = False
    return profile


def _capture_request(
    capture_id: str,
    *,
    board: str,
    pst_sn: str,
    title: str,
    start: str,
    end: str,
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
        body_bytes=f"qrs-ics-{capture_id}".encode(),
        parser_name="noticepilot_academic_schedule_source",
        parser_version="v0.1",
        source_items=(AcademicLiveSourceCaptureItem(
            pst_sn=pst_sn,
            source_url=detail_url,
            source_ordinal=0,
            source_record={
                "pstSn": pst_sn,
                "ttl": title,
                "etc1Cn": start,
                "etc3Cn": end,
            },
        ),),
    )


class QrsDirectFeedRenderErrorMappingTests(unittest.TestCase):
    def _resolved(self) -> ResolvedDirectFeed:
        return ResolvedDirectFeed(
            profile={},
            academic_scope_ids=("chuncheon_samcheok",),
            subscription_bundles=("fall_winter",),
            subscribed_at="2026-07-27T00:00:00Z",
            feed_id="feed_test",
            calendar_name="Academic",
            status="active",
        )

    def test_qrs_and_merge_integrity_errors_use_redacted_direct_feed_error(self):
        failures = (
            (
                "noticepilot_direct_feed_merge."
                "load_legacy_direct_feed_merge_records",
                DirectFeedMergeIntegrityError("secret merge detail"),
            ),
            (
                "noticepilot_qrs_direct_feed.load_qrs_direct_feed_records",
                QrsDirectFeedIntegrityError("secret QRS detail"),
            ),
        )
        for target, failure in failures:
            with self.subTest(target=target):
                with (
                    patch(
                        "noticepilot_postgres_direct_feed.resolve_direct_feed",
                        return_value=self._resolved(),
                    ),
                    patch(
                        "noticepilot_postgres_direct_feed."
                        "load_direct_feed_events",
                        return_value=(),
                    ),
                    patch(target, side_effect=failure),
                    self.assertRaises(DirectFeedIntegrityError) as raised,
                ):
                    render_direct_feed(
                        database_url="unused",
                        token="g" * 43,
                    )
                self.assertEqual(
                    str(raised.exception),
                    "direct feed integrity failed",
                )
                self.assertIsNone(raised.exception.__cause__)

    def test_qrs_and_merge_unavailable_errors_use_redacted_direct_feed_error(self):
        failures = (
            (
                "noticepilot_direct_feed_merge."
                "load_legacy_direct_feed_merge_records",
                DirectFeedMergeUnavailableError("secret merge detail"),
            ),
            (
                "noticepilot_qrs_direct_feed.load_qrs_direct_feed_records",
                QrsDirectFeedUnavailableError("secret QRS detail"),
            ),
        )
        for target, failure in failures:
            with self.subTest(target=target):
                with (
                    patch(
                        "noticepilot_postgres_direct_feed.resolve_direct_feed",
                        return_value=self._resolved(),
                    ),
                    patch(
                        "noticepilot_postgres_direct_feed."
                        "load_direct_feed_events",
                        return_value=(),
                    ),
                    patch(target, side_effect=failure),
                    self.assertRaises(DirectFeedUnavailableError) as raised,
                ):
                    render_direct_feed(
                        database_url="unused",
                        token="h" * 43,
                    )
                self.assertEqual(
                    str(raised.exception),
                    "academic direct-feed database is unavailable",
                )
                self.assertIsNone(raised.exception.__cause__)


@unittest.skipUnless(
    postgres_test_enabled(),
    "requires NOTICEPILOT_TEST_POSTGRES=true",
)
class PostgresQrsDirectFeedIcsTests(unittest.TestCase):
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
            database_url=self.database_url,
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
    ) -> str:
        capture = PostgresAcademicLiveSourceStore(
            database_url=self.database_url,
        ).persist(_capture_request(
            capture_id,
            board=board,
            pst_sn=pst_sn,
            title=title,
            start=start,
            end=end,
        ))
        item = self.parent_store.read_capture_items(capture.capture_row_id)[0]
        resolution = match_academic_capture_item(
            capture_item=item.to_matching_input(),
            parent_schedule=self.parent,
            term_bundle_policy=self.term,
        )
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

    def _activate(self, binding_id: str):
        return AcademicAuthorityActivationAdapter.from_database_url(
            self.database_url,
        ).activate(binding_id)

    def _provision(
        self,
        token: str,
        *,
        campuses: tuple[str, ...] = ("chuncheon",),
        bundles: tuple[str, ...] = ("fall_winter",),
        subscribed_at: str = "2026-07-27T00:00:00Z",
    ):
        return provision_direct_feed(
            database_url=self.database_url,
            subscription_profile=_profile(*campuses),
            subscription_bundles=bundles,
            token_factory=lambda: token,
            now=lambda: subscribed_at,
        )

    def _persist_legacy_event(self):
        fixture_root = ROOT.parents[1] / "test-corpus" / "fixtures"
        notice = json.loads((
            fixture_root
            / "knu-crawler-v0.4.4"
            / "normalized-notice-720.sample.json"
        ).read_text(encoding="utf-8"))
        candidate = json.loads((
            fixture_root
            / "knu-rule-candidates-v0.4"
            / "knu-720-900001.candidates.sample.json"
        ).read_text(encoding="utf-8"))["candidates"][0]
        value = adapt_existing_crawler_output(
            notice,
            candidate,
            academic_scope_id="chuncheon_samcheok",
            subscription_bundle="fall_winter",
        )
        projection = {
            **value.event_projection,
            "title": "Legacy academic schedule",
            "normalizedStart": "2026-08-03",
            "normalizedEnd": "2026-08-03",
            "isAllDay": True,
        }
        value = replace(
            value,
            event_projection=projection,
            projection_digest=sha256(json.dumps(
                projection,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")).hexdigest(),
        )
        persisted = persist_existing_crawler_academic_input(
            value,
            database_url=self.database_url,
        )
        legacy_url = (
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=900001"
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                "UPDATE noticepilot.source_notice SET canonical_source_url=%s "
                "WHERE source_notice_id=%s",
                (legacy_url, value.source_notice_id),
            )
        self.connection.commit()
        return persisted, legacy_url

    def _row_counts(self) -> tuple[int, ...]:
        tables = (
            "academic_live_source_capture",
            "academic_live_source_capture_item",
            "academic_parent_document",
            "academic_parent_schedule_row",
            "academic_live_source_authority_binding",
            "academic_authority_event_identity",
            "academic_authority_source_link",
            "academic_calendar_event_activation",
            "academic_calendar_event_head",
            "academic_authority_activation_receipt",
            "subscription_profile_revision",
            "subscription_profile_head",
            "academic_subscription_preference",
            "subscription_feed",
            "academic_direct_feed_registration",
            "feed_snapshot",
            "feed_snapshot_event",
            "subscription_feed_snapshot_history",
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT "
                + ",".join(
                    f"(SELECT count(*) FROM noticepilot.{table})"
                    for table in tables
                )
            )
            return tuple(int(value) for value in cursor.fetchone())

    def test_same_token_refresh_adds_approved_qrs_event_as_read_only_ics(self):
        token = "c" * 43
        provisioned = self._provision(token)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT feed_id, token_hash_sha256 FROM noticepilot.subscription_feed "
                "WHERE feed_id=%s",
                (provisioned.feed_id,),
            )
            before_feed = cursor.fetchone()

        before_activation = render_direct_feed(
            database_url=self.database_url,
            token=token,
        )
        self.assertIsNotNone(before_activation)
        assert before_activation is not None
        self.assertEqual(before_activation.event_count, 0)

        activation = self._activate(self._binding("qrs-ics-refresh"))
        before_render = self._row_counts()
        rendered = render_direct_feed(
            database_url=self.database_url,
            token=token,
        )
        repeated = render_direct_feed(
            database_url=self.database_url,
            token=token,
        )
        after_render = self._row_counts()

        self.assertIsNotNone(rendered)
        self.assertIsNotNone(repeated)
        assert rendered is not None and repeated is not None
        self.assertEqual(rendered.event_count, 1)
        self.assertEqual(rendered.body, repeated.body)
        self.assertEqual(before_render, after_render)
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT feed_id, token_hash_sha256 FROM noticepilot.subscription_feed "
                "WHERE feed_id=%s",
                (provisioned.feed_id,),
            )
            after_feed = cursor.fetchone()
        self.assertEqual(before_feed, after_feed)
        self.assertEqual(after_feed[0], provisioned.feed_id)
        self.assertEqual(after_feed[1][:12], provisioned.token_fingerprint)
        self.assertEqual(
            provisioned.subscription_path,
            f"/calendar/postgres/{token}.ics",
        )
        self.assertEqual(rendered.body.count(b"BEGIN:VEVENT\r\n"), 1)
        self.assertIn(
            f"UID:{activation.calendar_event_id}@noticepilot\r\n".encode(),
            rendered.body,
        )
        self.assertIn(b"SEQUENCE:0\r\n", rendered.body)
        self.assertIn(b"DTSTART;VALUE=DATE:20260812\r\n", rendered.body)
        self.assertIn(b"DTEND;VALUE=DATE:20260815\r\n", rendered.body)
        self.assertIn("DESCRIPTION:출처:".encode(), rendered.body)
        self.assertNotIn(b"\r\nURL:", rendered.body)

    def test_legacy_and_qrs_events_merge_into_one_ics_feed(self):
        token = "i" * 43
        self._provision(token)
        legacy, legacy_url = self._persist_legacy_event()
        qrs = self._activate(self._binding(
            "qrs-ics-legacy-merge",
            pst_sn="714501",
        ))

        rendered = render_direct_feed(
            database_url=self.database_url,
            token=token,
        )

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 2)
        self.assertEqual(rendered.body.count(b"BEGIN:VEVENT\r\n"), 2)
        self.assertIn(
            f"UID:{legacy.calendar_event_id}@noticepilot\r\n".encode(),
            rendered.body,
        )
        self.assertIn(
            f"UID:{qrs.calendar_event_id}@noticepilot\r\n".encode(),
            rendered.body,
        )
        unfolded = rendered.body.replace(b"\r\n ", b"")
        self.assertIn(
            f"DESCRIPTION:출처: {legacy_url}\r\n".encode(),
            unfolded,
        )
        self.assertIn(
            "DESCRIPTION:출처: https://www.kangwon.ac.kr/ko/bbs/714/"
            "detail.do?pstSn=714501\r\n".encode(),
            unfolded,
        )

    def test_strict_extension_keeps_uid_and_advances_sequence_and_dtend(self):
        token = "d" * 43
        self._provision(token)
        first = self._activate(self._binding(
            "qrs-ics-extension-first",
            pst_sn="201",
        ))
        first_render = render_direct_feed(
            database_url=self.database_url,
            token=token,
        )
        second = self._activate(self._binding(
            "qrs-ics-extension-second",
            pst_sn="202",
            end="2026-08-15",
        ))
        second_render = render_direct_feed(
            database_url=self.database_url,
            token=token,
        )

        self.assertEqual(first.calendar_event_id, second.calendar_event_id)
        self.assertIsNotNone(first_render)
        self.assertIsNotNone(second_render)
        assert first_render is not None and second_render is not None
        uid = f"UID:{first.calendar_event_id}@noticepilot\r\n".encode()
        self.assertIn(uid, first_render.body)
        self.assertIn(uid, second_render.body)
        self.assertIn(b"SEQUENCE:0\r\n", first_render.body)
        self.assertIn(b"DTEND;VALUE=DATE:20260815\r\n", first_render.body)
        self.assertIn(b"SEQUENCE:1\r\n", second_render.body)
        self.assertIn(b"DTEND;VALUE=DATE:20260816\r\n", second_render.body)
        self.assertEqual(second_render.body.count(b"BEGIN:VEVENT\r\n"), 1)

    def test_combined_scope_feed_renders_714_and_873_qrs_events(self):
        token = "e" * 43
        self._provision(
            token,
            campuses=("gangneung_wonju", "chuncheon"),
        )
        first = self._activate(self._binding(
            "qrs-ics-combined-714",
            board="714",
            pst_sn="714301",
        ))
        second = self._activate(self._binding(
            "qrs-ics-combined-873",
            board="873",
            pst_sn="873301",
        ))

        rendered = render_direct_feed(
            database_url=self.database_url,
            token=token,
        )

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 2)
        self.assertIn(
            f"UID:{first.calendar_event_id}@noticepilot\r\n".encode(),
            rendered.body,
        )
        self.assertIn(
            f"UID:{second.calendar_event_id}@noticepilot\r\n".encode(),
            rendered.body,
        )

    def test_scope_and_bundle_filters_exclude_nonmembers(self):
        token = "f" * 43
        self._provision(
            token,
            campuses=("chuncheon",),
            bundles=("spring_summer",),
            subscribed_at="2026-01-01T00:00:00Z",
        )
        spring = self._activate(self._binding(
            "qrs-ics-filter-spring",
            pst_sn="401",
            title="1학기 수강신청",
            start="2026-02-23",
            end="2026-02-25",
        ))
        fall = self._activate(self._binding(
            "qrs-ics-filter-fall",
            pst_sn="402",
        ))
        other_scope = self._activate(self._binding(
            "qrs-ics-filter-873",
            board="873",
            pst_sn="873402",
            title="1학기 수강신청",
            start="2026-02-23",
            end="2026-02-25",
        ))

        rendered = render_direct_feed(
            database_url=self.database_url,
            token=token,
        )

        self.assertIsNotNone(rendered)
        assert rendered is not None
        self.assertEqual(rendered.event_count, 1)
        self.assertIn(
            f"UID:{spring.calendar_event_id}@noticepilot\r\n".encode(),
            rendered.body,
        )
        self.assertNotIn(
            f"UID:{fall.calendar_event_id}@noticepilot\r\n".encode(),
            rendered.body,
        )
        self.assertNotIn(
            f"UID:{other_scope.calendar_event_id}@noticepilot\r\n".encode(),
            rendered.body,
        )


if __name__ == "__main__":
    unittest.main()
