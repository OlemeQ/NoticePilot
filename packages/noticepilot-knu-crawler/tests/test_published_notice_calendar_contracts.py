from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import unittest

from noticepilot_published_notice_calendar import (
    COLLECTION_CHECKPOINT_SCHEMA,
    NOTICE_LISTING_SCHEMA,
    PUBLISHED_ENTRY_SCHEMA,
    EntryTransition,
    ListingCheckpointUpdate,
    ListingCollectionCheckpoint,
    NoticeListing,
    PublishedNoticeCalendarEntry,
    PublishedNoticeCalendarError,
    PublishedNoticeCalendarProjection,
    derive_published_notice_uid,
    project_notice_listing,
    transition_published_notice_entry,
    validate_notice_listing,
)


VALID_LISTING = {
    "schemaVersion": "noticepilot.noticeListing.v0.1",
    "institutionId": "kangwon.ac.kr",
    "boardId": "720",
    "noticeId": "9199",
    "title": "  2026학년도   수강 안내  ",
    "publishedDate": "2026-07-28",
    "detailUrl": (
        "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199"
    ),
    "observedAt": "2026-08-16T01:02:03Z",
}
BUSINESS_NOTICE_BOARD_ID = "biz-community-notice"


def listing_payload(**changes: object) -> dict[str, object]:
    payload = deepcopy(VALID_LISTING)
    payload.update(changes)
    return payload


def projection(**changes: object) -> PublishedNoticeCalendarProjection:
    return project_notice_listing(
        validate_notice_listing(listing_payload(**changes))
    )


class NoticeListingContractTests(unittest.TestCase):
    def test_business_listing_accepts_only_the_canonical_list_derived_identity(self) -> None:
        payload = listing_payload(
            schemaVersion="noticepilot.noticeListing.v0.2",
            boardId=BUSINESS_NOTICE_BOARD_ID,
            noticeId="569131",
            title="모두의 창업 프로젝트 2차 통합 공고",
            campusLabel="춘천",
            publishedDate="2026-08-21",
            detailUrl=(
                "https://biz.kangwon.ac.kr/biz/community/notice.do"
                "?mode=view&articleNo=569131&article.offset=0&articleLimit=10"
            ),
        )

        try:
            listing = validate_notice_listing(payload)
        except PublishedNoticeCalendarError as error:
            self.fail(f"business listing contract is missing: {error.code}")
        projected = project_notice_listing(listing)

        self.assertEqual(listing.board_id, BUSINESS_NOTICE_BOARD_ID)
        self.assertEqual(listing.notice_id, "569131")
        self.assertEqual(listing.campus.campuses, ("chuncheon",))
        self.assertEqual(projected.summary, "모두의 창업 프로젝트 2차 통합 공고")
        self.assertEqual(projected.start_date, "2026-08-21")

    def assert_listing_invalid(self, payload: object) -> None:
        with self.assertRaises(PublishedNoticeCalendarError) as raised:
            validate_notice_listing(payload)  # type: ignore[arg-type]
        self.assertEqual(raised.exception.code, "listing_invalid")

    def test_valid_listing_normalizes_title_and_utc_timestamp_without_mutating_input(self) -> None:
        payload = listing_payload(observedAt="2026-08-16T01:02:03+00:00")
        before = deepcopy(payload)

        listing = validate_notice_listing(payload)

        self.assertEqual(payload, before)
        self.assertEqual(
            listing,
            NoticeListing(
                schema_version=NOTICE_LISTING_SCHEMA,
                institution_id="kangwon.ac.kr",
                board_id="720",
                notice_id="9199",
                title="2026학년도 수강 안내",
                published_date="2026-07-28",
                detail_url=(
                    "https://www.kangwon.ac.kr"
                    "/ko/bbs/720/detail.do?pstSn=9199"
                ),
                observed_at="2026-08-16T01:02:03Z",
            ),
        )

    def test_v2_listing_classifies_only_the_explicit_campus_label(self) -> None:
        payload = listing_payload(
            schemaVersion="noticepilot.noticeListing.v0.2",
            campusLabel="도계 / 춘천 삼척",
        )
        before = deepcopy(payload)

        listing = validate_notice_listing(payload)

        self.assertEqual(payload, before)
        self.assertEqual(listing.schema_version, "noticepilot.noticeListing.v0.2")
        self.assertEqual(listing.campus.scope, "specific")
        self.assertEqual(
            listing.campus.campuses,
            ("chuncheon", "samcheok", "dogye"),
        )
        self.assertEqual(listing.campus.source_label, "도계 / 춘천 삼척")

    def test_v2_listing_rejects_missing_extra_and_malformed_campus_evidence(self) -> None:
        valid = listing_payload(
            schemaVersion="noticepilot.noticeListing.v0.2",
            campusLabel="춘천",
        )
        missing = deepcopy(valid)
        missing.pop("campusLabel")
        extra = deepcopy(valid)
        extra["campusScope"] = {"scope": "all"}
        malformed = deepcopy(valid)
        malformed["campusLabel"] = "춘천\n삼척"

        for payload in (missing, extra, malformed):
            with self.subTest(payload=payload):
                self.assert_listing_invalid(payload)

    def test_each_new_board_rejects_malformed_list_fields_without_mutating_input(self) -> None:
        for board_id in ("504", "715", "717", "719"):
            base = listing_payload(
                schemaVersion="noticepilot.noticeListing.v0.2",
                boardId=board_id,
                campusLabel="춘천",
                detailUrl=(
                    "https://www.kangwon.ac.kr"
                    f"/ko/bbs/{board_id}/detail.do?pstSn=9199"
                ),
            )
            invalid_values = (
                {**base, "publishedDate": "2026-02-29"},
                {**base, "campusLabel": "춘천\n삼척"},
                {
                    **base,
                    "detailUrl": (
                        "https://www.kangwon.ac.kr"
                        f"/ko/bbs/{board_id}/detail.do?pstSn=9200"
                    ),
                },
            )
            for payload in invalid_values:
                with self.subTest(board_id=board_id, payload=payload):
                    before = deepcopy(payload)
                    self.assert_listing_invalid(payload)
                    self.assertEqual(payload, before)

    def test_listing_rejects_wrong_shape_identity_and_scalar_types(self) -> None:
        invalid_payloads = []

        unknown = listing_payload()
        unknown["unknown"] = "value"
        invalid_payloads.append(unknown)

        missing = listing_payload()
        missing.pop("title")
        invalid_payloads.append(missing)

        for key, value in (
            ("schemaVersion", "noticepilot.noticeListing.v0.3"),
            ("institutionId", "example.edu"),
            ("boardId", "716"),
            ("boardId", "718"),
            ("boardId", 720),
            ("noticeId", ""),
            ("noticeId", "９１９９"),
            ("noticeId", "9199a"),
            ("title", None),
            ("publishedDate", 20260728),
            ("detailUrl", None),
            ("observedAt", None),
        ):
            invalid_payloads.append(listing_payload(**{key: value}))

        for payload in (None, [], "listing", *invalid_payloads):
            with self.subTest(payload=payload):
                self.assert_listing_invalid(payload)

    def test_listing_rejects_empty_control_and_overlong_titles(self) -> None:
        invalid_titles = (
            "",
            " \t\r\n ",
            "safe\x00unsafe",
            "safe\x7funsafe",
            "가" * 501,
        )

        for title in invalid_titles:
            with self.subTest(title_length=len(title)):
                self.assert_listing_invalid(listing_payload(title=title))

        accepted = validate_notice_listing(listing_payload(title="가" * 500))
        self.assertEqual(len(accepted.title), 500)

    def test_listing_requires_a_real_canonical_gregorian_date(self) -> None:
        for published_date in (
            "2026-02-29",
            "2026-07-32",
            "20260728",
            "26-07-28",
            "2026-7-28",
        ):
            with self.subTest(published_date=published_date):
                self.assert_listing_invalid(
                    listing_payload(publishedDate=published_date)
                )

        leap_day = validate_notice_listing(
            listing_payload(publishedDate="2028-02-29")
        )
        self.assertEqual(leap_day.published_date, "2028-02-29")

    def test_listing_rejects_every_noncanonical_detail_url_variant(self) -> None:
        invalid_urls = (
            "http://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199",
            "https://example.invalid/ko/bbs/720/detail.do?pstSn=9199",
            "https://user@www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199",
            "https://www.kangwon.ac.kr:444/ko/bbs/720/detail.do?pstSn=9199",
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199#top",
            "https://www.kangwon.ac.kr/ko/bbs/721/detail.do?pstSn=9199",
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9200",
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199&pstSn=9199",
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199&page=1",
            "https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=%39%31%39%39",
        )

        for detail_url in invalid_urls:
            with self.subTest(detail_url=detail_url):
                self.assert_listing_invalid(
                    listing_payload(detailUrl=detail_url)
                )

    def test_listing_requires_an_aware_zero_offset_timestamp(self) -> None:
        invalid_timestamps = (
            "2026-08-16T01:02:03",
            "2026-08-16T10:02:03+09:00",
            "2026-08-16",
            "not-a-timestamp",
        )

        for observed_at in invalid_timestamps:
            with self.subTest(observed_at=observed_at):
                self.assert_listing_invalid(
                    listing_payload(observedAt=observed_at)
                )

        fractional = validate_notice_listing(
            listing_payload(observedAt="2026-08-16T01:02:03.125Z")
        )
        self.assertEqual(fractional.observed_at, "2026-08-16T01:02:03.125000Z")


class PublishedNoticeIdentityTests(unittest.TestCase):
    def test_uid_matches_the_fixed_nul_framed_vector(self) -> None:
        self.assertEqual(
            derive_published_notice_uid("kangwon.ac.kr", "720", "9199"),
            (
                "30a6041967042addcaa55d5a8dbd9ff673d4532af9e29faa7cef2fd2ae5b4c5b"
                "@noticepilot"
            ),
        )

    def test_uid_changes_for_each_identity_component_and_rejects_invalid_identity(self) -> None:
        baseline = derive_published_notice_uid("kangwon.ac.kr", "720", "9199")
        variations = (
            ("example.edu", "720", "9199"),
            ("kangwon.ac.kr", "721", "9199"),
            ("kangwon.ac.kr", "720", "9200"),
        )

        for identity in variations:
            with self.subTest(identity=identity):
                self.assertNotEqual(
                    derive_published_notice_uid(*identity),
                    baseline,
                )

        for identity in (
            ("Example.edu", "720", "9199"),
            ("example\x00.edu", "720", "9199"),
            ("kangwon.ac.kr", "716", "9199"),
            ("kangwon.ac.kr", "718", "9199"),
            ("kangwon.ac.kr", "720", "９１９９"),
        ):
            with self.subTest(identity=identity):
                with self.assertRaises(PublishedNoticeCalendarError) as raised:
                    derive_published_notice_uid(*identity)
                self.assertEqual(raised.exception.code, "identity_invalid")

    def test_each_configured_board_preserves_identity_and_starts_at_sequence_zero(self) -> None:
        expected_uids = {
            "504": "c4cc0d74ccd00ce2e04604aa4f68186c0080bfd2d71606c0a09dee2215d97219@noticepilot",
            "715": "06d1ddef7f017fbcef93dc22f4d1b03d1fada0b42dedb109ce2bd5507bc326f0@noticepilot",
            "717": "bab39ef678af79a5e6909f4178c99f6d9d84c15e474f154a4471eb4dc17c1807@noticepilot",
            "719": "a8070b1558564b6fbdf1ca29fcc8f4b7e261852af3d72d2d97e0ae6cd488cd57@noticepilot",
            "720": "30a6041967042addcaa55d5a8dbd9ff673d4532af9e29faa7cef2fd2ae5b4c5b@noticepilot",
            "721": "dc36d18cfcbb3a2a547b03639900f9ee71cff479a7726ff462651189321d5f09@noticepilot",
        }

        for board_id, expected_uid in expected_uids.items():
            with self.subTest(board_id=board_id):
                payload = listing_payload(
                    boardId=board_id,
                    detailUrl=(
                        "https://www.kangwon.ac.kr"
                        f"/ko/bbs/{board_id}/detail.do?pstSn=9199"
                    ),
                )
                before = deepcopy(payload)
                try:
                    incoming = project_notice_listing(validate_notice_listing(payload))
                except PublishedNoticeCalendarError as error:
                    self.fail(f"configured Board {board_id} was rejected: {error.code}")
                entry = transition_published_notice_entry(None, incoming).entry

                self.assertEqual(payload, before)
                self.assertEqual(entry.board_id, board_id)
                self.assertEqual(entry.notice_id, "9199")
                self.assertEqual(entry.uid, expected_uid)
                self.assertEqual(entry.sequence, 0)

    def test_projection_maps_only_approved_fields_and_mutable_values_do_not_change_uid(self) -> None:
        baseline = projection()
        changed = projection(
            title="정정된 수강 안내",
            publishedDate="2026-07-29",
            detailUrl=(
                "https://www.kangwon.ac.kr"
                "/ko/bbs/720/detail.do?pstSn=9199"
            ),
            observedAt="2026-08-17T01:02:03Z",
        )

        self.assertEqual(
            baseline,
            PublishedNoticeCalendarProjection(
                institution_id="kangwon.ac.kr",
                board_id="720",
                notice_id="9199",
                uid=(
                    "30a6041967042addcaa55d5a8dbd9ff673d4532af9e29faa7cef2fd2ae5b4c5b"
                    "@noticepilot"
                ),
                summary="2026학년도 수강 안내",
                start_date="2026-07-28",
                source_url=(
                    "https://www.kangwon.ac.kr"
                    "/ko/bbs/720/detail.do?pstSn=9199"
                ),
                observed_at="2026-08-16T01:02:03Z",
            ),
        )
        self.assertEqual(changed.uid, baseline.uid)

    def test_projection_rejects_unvalidated_or_wrong_input_type(self) -> None:
        manually_constructed = NoticeListing(
            schema_version=NOTICE_LISTING_SCHEMA,
            institution_id="kangwon.ac.kr",
            board_id="720",
            notice_id="9199",
            title="safe\x00unsafe",
            published_date="2026-07-28",
            detail_url=VALID_LISTING["detailUrl"],
            observed_at="2026-08-16T01:02:03Z",
        )

        for value in (manually_constructed, VALID_LISTING):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(PublishedNoticeCalendarError) as raised:
                    project_notice_listing(value)  # type: ignore[arg-type]
                self.assertEqual(raised.exception.code, "projection_invalid")


class PublishedNoticeTransitionTests(unittest.TestCase):
    def test_campus_only_change_keeps_uid_and_increments_sequence_once(self) -> None:
        original = project_notice_listing(
            validate_notice_listing(
                listing_payload(
                    schemaVersion="noticepilot.noticeListing.v0.2",
                    campusLabel="춘천",
                )
            )
        )
        current = transition_published_notice_entry(None, original).entry
        changed = project_notice_listing(
            validate_notice_listing(
                listing_payload(
                    schemaVersion="noticepilot.noticeListing.v0.2",
                    campusLabel="춘천 삼척",
                    observedAt="2026-08-17T01:02:03Z",
                )
            )
        )

        transition = transition_published_notice_entry(current, changed)

        self.assertEqual(transition.state, "updated")
        self.assertEqual(transition.entry.uid, current.uid)
        self.assertEqual(transition.entry.sequence, 1)
        self.assertEqual(
            transition.entry.campus.campuses,
            ("chuncheon", "samcheok"),
        )

    def test_new_projection_creates_sequence_zero_with_all_timestamps_equal(self) -> None:
        incoming = projection()

        transition = transition_published_notice_entry(None, incoming)

        self.assertEqual(
            transition,
            EntryTransition(
                state="inserted",
                entry=PublishedNoticeCalendarEntry(
                    schema_version=PUBLISHED_ENTRY_SCHEMA,
                    institution_id="kangwon.ac.kr",
                    board_id="720",
                    notice_id="9199",
                    uid=incoming.uid,
                    summary="2026학년도 수강 안내",
                    start_date="2026-07-28",
                    source_url=(
                        "https://www.kangwon.ac.kr"
                        "/ko/bbs/720/detail.do?pstSn=9199"
                    ),
                    sequence=0,
                    first_observed_at="2026-08-16T01:02:03Z",
                    last_observed_at="2026-08-16T01:02:03Z",
                    last_changed_at="2026-08-16T01:02:03Z",
                ),
            ),
        )

    def test_later_equivalent_observation_advances_only_last_observed_at(self) -> None:
        current = transition_published_notice_entry(None, projection()).entry
        incoming = projection(observedAt="2026-08-17T01:02:03Z")

        transition = transition_published_notice_entry(current, incoming)

        self.assertEqual(transition.state, "unchanged")
        self.assertEqual(
            transition.entry,
            replace(current, last_observed_at="2026-08-17T01:02:03Z"),
        )

    def test_fractional_utc_observations_keep_chronological_order(self) -> None:
        current = transition_published_notice_entry(None, projection()).entry
        fractional = transition_published_notice_entry(
            current,
            projection(observedAt="2026-08-16T01:02:03.125Z"),
        ).entry

        transition = transition_published_notice_entry(
            fractional,
            projection(observedAt="2026-08-16T01:02:03.250Z"),
        )

        self.assertEqual(transition.state, "unchanged")
        self.assertEqual(
            transition.entry.last_observed_at,
            "2026-08-16T01:02:03.250000Z",
        )

    def test_each_mutable_correction_keeps_uid_and_increments_sequence_once(self) -> None:
        current = transition_published_notice_entry(None, projection()).entry
        corrections = (
            {"title": "정정된 수강 안내"},
            {"publishedDate": "2026-07-29"},
            {
                "detailUrl": (
                    "https://kangwon.ac.kr"
                    "/ko/bbs/720/detail.do?pstSn=9199"
                )
            },
        )

        for correction in corrections:
            with self.subTest(correction=correction):
                incoming = projection(
                    **correction,
                    observedAt="2026-08-17T01:02:03Z",
                )
                transition = transition_published_notice_entry(current, incoming)

                expected_summary = str(
                    correction.get("title", "2026학년도 수강 안내")
                )
                expected_date = str(
                    correction.get("publishedDate", "2026-07-28")
                )
                self.assertEqual(transition.state, "updated")
                self.assertEqual(transition.entry.uid, current.uid)
                self.assertEqual(transition.entry.sequence, 1)
                self.assertEqual(transition.entry.summary, expected_summary)
                self.assertEqual(transition.entry.start_date, expected_date)
                self.assertEqual(
                    transition.entry.last_changed_at,
                    "2026-08-17T01:02:03Z",
                )

    def test_combined_correction_increments_sequence_only_once(self) -> None:
        current = transition_published_notice_entry(None, projection()).entry
        incoming = PublishedNoticeCalendarProjection(
            institution_id=current.institution_id,
            board_id=current.board_id,
            notice_id=current.notice_id,
            uid=current.uid,
            summary="정정된 수강 안내",
            start_date="2026-07-29",
            source_url=(
                "https://kangwon.ac.kr"
                "/ko/bbs/720/detail.do?pstSn=9199"
            ),
            observed_at="2026-08-17T01:02:03Z",
        )

        transition = transition_published_notice_entry(current, incoming)

        self.assertEqual(transition.state, "updated")
        self.assertEqual(transition.entry.sequence, 1)

    def test_older_observation_is_stale_and_preserves_current_entry(self) -> None:
        current = transition_published_notice_entry(
            None,
            projection(observedAt="2026-08-17T01:02:03Z"),
        ).entry
        incoming = projection(
            title="오래된 제목",
            observedAt="2026-08-16T01:02:03Z",
        )

        transition = transition_published_notice_entry(current, incoming)

        self.assertEqual(transition, EntryTransition("stale", current))

    def test_equal_timestamp_equivalent_retry_is_unchanged_without_mutation(self) -> None:
        current = transition_published_notice_entry(None, projection()).entry

        transition = transition_published_notice_entry(current, projection())

        self.assertEqual(transition, EntryTransition("unchanged", current))

    def test_equal_timestamp_divergence_conflicts_and_preserves_current_entry(self) -> None:
        current = transition_published_notice_entry(None, projection()).entry
        incoming = projection(title="동일 시각의 충돌 제목")

        transition = transition_published_notice_entry(current, incoming)

        self.assertEqual(transition, EntryTransition("conflict", current))

    def test_transition_rejects_identity_mismatch_and_corrupt_persisted_entry(self) -> None:
        current = transition_published_notice_entry(None, projection()).entry
        other_board = projection(
            boardId="721",
            detailUrl=(
                "https://www.kangwon.ac.kr"
                "/ko/bbs/721/detail.do?pstSn=9199"
            ),
        )
        corrupt = replace(current, uid="invalid@noticepilot")

        for persisted, incoming in (
            (current, other_board),
            (corrupt, projection()),
        ):
            with self.subTest(persisted=persisted, incoming=incoming):
                with self.assertRaises(PublishedNoticeCalendarError) as raised:
                    transition_published_notice_entry(persisted, incoming)
                self.assertEqual(raised.exception.code, "transition_invalid")

    def test_transition_rejects_sequence_timestamp_inconsistency(self) -> None:
        current = transition_published_notice_entry(None, projection()).entry
        invalid_entries = (
            replace(
                current,
                last_observed_at="2026-08-17T01:02:03Z",
                last_changed_at="2026-08-17T01:02:03Z",
            ),
            replace(current, sequence=1),
            replace(
                current,
                last_changed_at="2026-08-17T01:02:03Z",
            ),
        )

        for invalid in invalid_entries:
            with self.subTest(invalid=invalid):
                with self.assertRaises(PublishedNoticeCalendarError) as raised:
                    transition_published_notice_entry(invalid, projection())
                self.assertEqual(raised.exception.code, "transition_invalid")


class SupportingContractShapeTests(unittest.TestCase):
    def test_checkpoint_shapes_hold_the_exact_versioned_frontier_contract(self) -> None:
        checkpoint = ListingCollectionCheckpoint(
            schema_version=COLLECTION_CHECKPOINT_SCHEMA,
            institution_id="kangwon.ac.kr",
            board_id="720",
            generation=1,
            bootstrap_completed=True,
            frontier_notice_ids=("9199", "9198", "9197"),
            last_clean_at="2026-08-16T01:02:03Z",
            updated_at="2026-08-16T01:02:03Z",
        )
        update = ListingCheckpointUpdate(
            institution_id="kangwon.ac.kr",
            board_id="720",
            expected_generation=1,
            next_frontier_notice_ids=("9202", "9201", "9200"),
            bootstrap_completed=True,
            observed_at="2026-08-17T01:02:03Z",
        )

        self.assertEqual(checkpoint.schema_version, COLLECTION_CHECKPOINT_SCHEMA)
        self.assertEqual(update.expected_generation, checkpoint.generation)
        self.assertEqual(update.next_frontier_notice_ids[0], "9202")

    def test_checkpoint_rejects_invalid_identity_generation_frontier_and_time(self) -> None:
        valid = {
            "schema_version": COLLECTION_CHECKPOINT_SCHEMA,
            "institution_id": "kangwon.ac.kr",
            "board_id": "720",
            "generation": 1,
            "bootstrap_completed": True,
            "frontier_notice_ids": ("9199", "9198", "9197"),
            "last_clean_at": "2026-08-16T01:02:03Z",
            "updated_at": "2026-08-16T01:02:03Z",
        }
        invalid_changes = (
            {"schema_version": "noticepilot.unknown.v0.1"},
            {"institution_id": "example.edu"},
            {"board_id": "716"},
            {"generation": 0},
            {"generation": True},
            {"bootstrap_completed": False},
            {"frontier_notice_ids": ()},
            {"frontier_notice_ids": ("9199", "9199")},
            {"frontier_notice_ids": ("９１９９",)},
            {"last_clean_at": "2026-08-16T10:02:03+09:00"},
            {"updated_at": "2026-08-15T01:02:03Z"},
        )

        for changes in invalid_changes:
            with self.subTest(changes=changes):
                values = {**valid, **changes}
                with self.assertRaises(PublishedNoticeCalendarError) as raised:
                    ListingCollectionCheckpoint(**values)
                self.assertEqual(raised.exception.code, "checkpoint_invalid")

    def test_checkpoint_update_rejects_invalid_cas_and_frontier_values(self) -> None:
        valid = {
            "institution_id": "kangwon.ac.kr",
            "board_id": "721",
            "expected_generation": None,
            "next_frontier_notice_ids": ("8200", "8199", "8198"),
            "bootstrap_completed": True,
            "observed_at": "2026-08-16T01:02:03Z",
        }
        invalid_changes = (
            {"institution_id": "example.edu"},
            {"board_id": "718"},
            {"expected_generation": 0},
            {"expected_generation": True},
            {"next_frontier_notice_ids": ()},
            {"next_frontier_notice_ids": ("8200", "8200")},
            {"next_frontier_notice_ids": ("not-numeric",)},
            {"bootstrap_completed": False},
            {"observed_at": "2026-08-16T01:02:03"},
        )

        for changes in invalid_changes:
            with self.subTest(changes=changes):
                values = {**valid, **changes}
                with self.assertRaises(PublishedNoticeCalendarError) as raised:
                    ListingCheckpointUpdate(**values)
                self.assertEqual(raised.exception.code, "checkpoint_invalid")


if __name__ == "__main__":
    unittest.main()
