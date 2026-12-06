from __future__ import annotations

from dataclasses import replace
from itertools import permutations
import unittest

import noticepilot_published_notice_ics as ics_subject

from noticepilot_published_notice_calendar import (
    PUBLISHED_ENTRY_SCHEMA,
    PublishedNoticeCalendarEntry,
    PublishedNoticeCalendarError,
    derive_published_notice_uid,
)
from noticepilot_published_notice_campus import (
    CAMPUS_PREFERENCE_SCHEMA_VERSION,
    PublishedNoticeCampusPreference,
    classify_published_notice_campus,
)
from noticepilot_published_notice_ics import (
    PublishedNoticeIcsError,
    project_personal_published_notice_feed,
    project_personal_published_notice_entries,
    serialize_personal_published_notice_calendar_ics,
    serialize_published_notice_calendar_ics,
)


INSTITUTION_ID = "kangwon.ac.kr"
BUSINESS_NOTICE_BOARD_ID = "biz-community-notice"
_CAMPUS_UNSET = object()


def entry(
    *,
    board_id: str = "720",
    notice_id: str = "9199",
    summary: str = "Synthetic notice 9199",
    start_date: str = "2026-08-31",
    source_host: str = "www.kangwon.ac.kr",
    sequence: int = 0,
    first_observed_at: str = "2026-08-16T01:02:03Z",
    last_observed_at: str = "2026-08-16T01:02:03Z",
    last_changed_at: str = "2026-08-16T01:02:03Z",
    campus_label: object = _CAMPUS_UNSET,
) -> PublishedNoticeCalendarEntry:
    return PublishedNoticeCalendarEntry(
        schema_version=PUBLISHED_ENTRY_SCHEMA,
        institution_id=INSTITUTION_ID,
        board_id=board_id,
        notice_id=notice_id,
        uid=derive_published_notice_uid(
            INSTITUTION_ID,
            board_id,
            notice_id,
        ),
        summary=summary,
        start_date=start_date,
        source_url=(
            "https://biz.kangwon.ac.kr/biz/community/notice.do"
            f"?mode=view&articleNo={notice_id}&article.offset=0&articleLimit=10"
            if board_id == BUSINESS_NOTICE_BOARD_ID
            else f"https://{source_host}/ko/bbs/{board_id}/detail.do?pstSn={notice_id}"
        ),
        sequence=sequence,
        first_observed_at=first_observed_at,
        last_observed_at=last_observed_at,
        last_changed_at=last_changed_at,
        campus=(
            None
            if campus_label is _CAMPUS_UNSET
            else classify_published_notice_campus(campus_label)
        ),
    )


def unfolded_lines(body: bytes) -> list[str]:
    physical = body.decode("utf-8").split("\r\n")
    lines: list[str] = []
    for line in physical:
        if not line:
            continue
        if line.startswith(" "):
            if not lines:
                raise AssertionError("orphan ICS continuation line")
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def event_blocks(body: bytes) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in unfolded_lines(body):
        if line == "BEGIN:VEVENT":
            if current is not None:
                raise AssertionError("nested VEVENT")
            current = [line]
        elif current is not None:
            current.append(line)
            if line == "END:VEVENT":
                blocks.append(current)
                current = None
    if current is not None:
        raise AssertionError("unterminated VEVENT")
    return blocks


class PublishedNoticeCalendarIcsTests(unittest.TestCase):
    def test_business_notice_personal_event_keeps_title_and_exposes_notice_link(self) -> None:
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=True,
        )
        try:
            item = entry(
                board_id=BUSINESS_NOTICE_BOARD_ID,
                notice_id="569131",
                summary="모두의 창업 프로젝트 2차 통합 공고",
                start_date="2026-08-21",
                campus_label="춘천",
            )
        except PublishedNoticeCalendarError as error:
            self.fail(f"business calendar identity is missing: {error.code}")

        projected = project_personal_published_notice_entries(
            entries=(item,),
            preference=preference,
        )
        body = serialize_personal_published_notice_calendar_ics(
            calendar_name="강원대학교 학생 공지",
            entries=(item,),
            preference=preference,
        )
        block = event_blocks(body)[0]

        self.assertEqual(projected[0].summary, item.summary)
        self.assertIn("SUMMARY:모두의 창업 프로젝트 2차 통합 공고", block)
        self.assertIn("DTSTART;VALUE=DATE:20260821", block)
        self.assertIn(f"DESCRIPTION:{item.source_url}", block)
        self.assertIn(f"URL:{item.source_url}", block)
        self.assertFalse(any(line.startswith("ATTACH") for line in block))

    def test_business_exact_title_suppression_runs_after_campus_filter(self) -> None:
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=False,
        )
        source_entries = (
            entry(
                board_id=BUSINESS_NOTICE_BOARD_ID,
                notice_id="568784",
                summary="2026학년도 2학기 국립공주대학교 교류 수학 안내",
                start_date="2026-08-19",
                campus_label="춘천",
            ),
            entry(
                board_id="720",
                notice_id="2569",
                summary="2026학년도 2학기 국립공주대학교 교류 수학 안내",
                start_date="2026-08-19",
                campus_label="삼척",
            ),
            entry(
                board_id="720",
                notice_id="2570",
                summary="2026학년도 2학기 국립공주대학교 교류 수학 안내",
                start_date="2026-08-20",
                campus_label="춘천",
            ),
            entry(
                board_id=BUSINESS_NOTICE_BOARD_ID,
                notice_id="562258",
                summary="2026학년도 2학기 휴학 및 복학 신청 안내",
                start_date="2026-06-08",
                campus_label="춘천",
            ),
            entry(
                board_id="720",
                notice_id="2465",
                summary="2026학년도 2학기 휴학 및 복학 신청 안내(춘천)",
                start_date="2026-06-09",
                campus_label="춘천",
            ),
        )

        result = project_personal_published_notice_feed(
            entries=source_entries,
            preference=preference,
        )

        self.assertEqual(result.campus_excluded_count, 1)
        self.assertEqual(result.deduplicated_count, 1)
        self.assertEqual(
            tuple((item.board_id, item.notice_id) for item in result.entries),
            (
                ("720", "2465"),
                ("720", "2570"),
                (BUSINESS_NOTICE_BOARD_ID, "562258"),
            ),
        )

    def test_campus_filter_excludes_exact_title_candidate_before_business_suppression(
        self,
    ) -> None:
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=False,
        )
        source_entries = (
            entry(
                board_id=BUSINESS_NOTICE_BOARD_ID,
                notice_id="568784",
                summary="캠퍼스 필터 이후 중복 검사",
                campus_label="춘천",
            ),
            entry(
                board_id="720",
                notice_id="2569",
                summary="캠퍼스 필터 이후 중복 검사",
                campus_label="삼척",
            ),
        )

        result = project_personal_published_notice_feed(
            entries=source_entries,
            preference=preference,
        )

        self.assertEqual(result.campus_excluded_count, 1)
        self.assertEqual(result.deduplicated_count, 0)
        self.assertEqual(
            tuple((item.board_id, item.notice_id) for item in result.entries),
            ((BUSINESS_NOTICE_BOARD_ID, "568784"),),
        )

    def test_business_exact_title_suppression_is_independent_of_715_precedence(
        self,
    ) -> None:
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=False,
        )
        source_entries = (
            entry(
                board_id=BUSINESS_NOTICE_BOARD_ID,
                notice_id="568784",
                summary="학생 축제",
                start_date="2026-08-31",
                campus_label="춘천",
            ),
            entry(
                board_id="504",
                notice_id="5001",
                summary="학생 축제",
                start_date="2026-08-31",
                campus_label="춘천",
            ),
            entry(
                board_id="715",
                notice_id="7101",
                summary="[행사안내] 학생 축제",
                start_date="2026-08-31",
                campus_label="춘천",
            ),
        )

        result = project_personal_published_notice_feed(
            entries=source_entries,
            preference=preference,
        )
        counts_by_board = {count.board_id: count for count in result.board_counts}

        self.assertEqual(result.deduplicated_count, 2)
        self.assertEqual(
            tuple((item.board_id, item.notice_id) for item in result.entries),
            (("715", "7101"),),
        )
        self.assertEqual(
            (
                counts_by_board[BUSINESS_NOTICE_BOARD_ID].deduplicated_count,
                counts_by_board["504"].deduplicated_count,
                counts_by_board["715"].included_count,
            ),
            (1, 1, 1),
        )

    def test_personal_feed_reports_campus_and_deduplication_counts_without_source_mutation(self) -> None:
        project_feed = getattr(
            ics_subject,
            "project_personal_published_notice_feed",
            None,
        )
        self.assertIsNotNone(
            project_feed,
            "project_personal_published_notice_feed is missing",
        )
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=False,
        )
        source_entries = (
            entry(
                board_id="719",
                notice_id="7401",
                summary="캠퍼스 불명 공지",
                campus_label=None,
            ),
            entry(
                board_id="504",
                notice_id="5001",
                summary="[일반공지] 학생 축제",
                campus_label="춘천",
            ),
            entry(
                board_id="721",
                notice_id="7201",
                summary="[장학공지] 학생 축제",
                campus_label="춘천",
            ),
            entry(
                board_id="717",
                notice_id="7301",
                summary="삼척 취업 공지",
                campus_label="삼척",
            ),
            entry(
                board_id="720",
                notice_id="7501",
                summary="전체 대상",
                campus_label="전체",
            ),
            entry(
                board_id="715",
                notice_id="7101",
                summary="[행사안내] 학생 축제",
                campus_label="춘천",
            ),
        )
        source_before = tuple(source_entries)

        result = project_feed(entries=source_entries, preference=preference)
        reversed_result = project_feed(
            entries=tuple(reversed(source_entries)),
            preference=preference,
        )

        self.assertEqual(result, reversed_result)
        self.assertEqual(source_entries, source_before)
        self.assertEqual(
            (
                result.source_count,
                result.campus_excluded_count,
                result.deduplicated_count,
                result.included_count,
                result.excluded_count,
            ),
            (6, 2, 1, 3, 3),
        )
        self.assertEqual(
            tuple((item.board_id, item.notice_id) for item in result.entries),
            (("715", "7101"), ("720", "7501"), ("721", "7201")),
        )
        self.assertEqual(
            tuple(item.summary for item in result.entries),
            (
                "[춘천] [행사안내] 학생 축제",
                "[전체] 전체 대상",
                "[춘천] [장학공지] 학생 축제",
            ),
        )
        source_by_identity = {
            (item.board_id, item.notice_id): item for item in source_entries
        }
        for display in result.entries:
            source = source_by_identity[(display.board_id, display.notice_id)]
            self.assertEqual(display.uid, source.uid)
            self.assertEqual(display.sequence, source.sequence)
            self.assertEqual(display.source_url, source.source_url)
        self.assertEqual(
            tuple(
                (
                    count.board_id,
                    count.source_count,
                    count.campus_excluded_count,
                    count.deduplicated_count,
                    count.included_count,
                    count.excluded_count,
                )
                for count in result.board_counts
            ),
            (
                ("504", 1, 0, 1, 0, 1),
                ("715", 1, 0, 0, 1, 0),
                ("717", 1, 1, 0, 0, 1),
                ("719", 1, 1, 0, 0, 1),
                ("720", 1, 0, 0, 1, 0),
                ("721", 1, 0, 0, 1, 0),
                ("biz-community-notice", 0, 0, 0, 0, 0),
            ),
        )
        self.assertEqual(
            result.source_count,
            result.included_count + result.excluded_count,
        )

        first_body = serialize_personal_published_notice_calendar_ics(
            calendar_name="강원대학교 학생 공지",
            entries=source_entries,
            preference=preference,
        )
        second_body = serialize_personal_published_notice_calendar_ics(
            calendar_name="강원대학교 학생 공지",
            entries=tuple(reversed(source_entries)),
            preference=preference,
        )
        self.assertEqual(first_body, second_body)
        self.assertEqual(len(event_blocks(first_body)), 3)
        self.assertNotIn("캠퍼스 확인 필요", first_body.decode("utf-8"))
        self.assertNotIn("일반공지", first_body.decode("utf-8"))

    def test_personal_projection_filters_and_prefixes_without_changing_identity(self) -> None:
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=True,
        )
        source_entries = (
            entry(notice_id="9101", summary="춘천 공지", campus_label="춘천", sequence=1,
                  last_observed_at="2026-08-17T01:02:03Z", last_changed_at="2026-08-17T01:02:03Z"),
            entry(notice_id="9102", summary="다중 공지", campus_label="삼척 춘천", sequence=1,
                  last_observed_at="2026-08-17T01:02:03Z", last_changed_at="2026-08-17T01:02:03Z"),
            entry(notice_id="9103", summary="전체 공지", campus_label="전체", sequence=1,
                  last_observed_at="2026-08-17T01:02:03Z", last_changed_at="2026-08-17T01:02:03Z"),
            entry(notice_id="9104", summary="불명확 공지", campus_label=None, sequence=1,
                  last_observed_at="2026-08-17T01:02:03Z", last_changed_at="2026-08-17T01:02:03Z"),
            entry(notice_id="9105", summary="삼척 공지", campus_label="삼척", sequence=1,
                  last_observed_at="2026-08-17T01:02:03Z", last_changed_at="2026-08-17T01:02:03Z"),
        )

        projected = project_personal_published_notice_entries(
            entries=source_entries,
            preference=preference,
        )
        body = serialize_personal_published_notice_calendar_ics(
            calendar_name="개인 공지",
            entries=source_entries,
            preference=preference,
        )

        self.assertEqual(
            tuple(item.notice_id for item in projected),
            ("9101", "9102", "9103", "9104"),
        )
        self.assertEqual(
            tuple(item.summary for item in projected),
            (
                "[춘천] 춘천 공지",
                "[춘천·삼척] 다중 공지",
                "[전체] 전체 공지",
                "[캠퍼스 확인 필요] 불명확 공지",
            ),
        )
        for source, display in zip(source_entries[:4], projected, strict=True):
            self.assertEqual(display.uid, source.uid)
            self.assertEqual(display.sequence, source.sequence)
        self.assertEqual(len(event_blocks(body)), 4)
        self.assertNotIn("삼척 공지", body.decode("utf-8"))

    def test_personal_serializer_preserves_and_folds_a_500_code_point_source_title(self) -> None:
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=True,
        )
        source_title = "가" * 500

        body = serialize_personal_published_notice_calendar_ics(
            calendar_name="긴 제목",
            entries=(entry(summary=source_title, campus_label="춘천"),),
            preference=preference,
        )

        self.assertIn("SUMMARY:[춘천] " + source_title, unfolded_lines(body))
        self.assertTrue(
            all(len(line) <= 75 for line in body.split(b"\r\n") if line)
        )

    def test_personal_projection_rejects_unbackfilled_entries_and_invalid_preference(self) -> None:
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=True,
        )

        with self.assertRaises(PublishedNoticeIcsError):
            project_personal_published_notice_entries(
                entries=(entry(),),
                preference=preference,
            )
        with self.assertRaises(PublishedNoticeIcsError):
            project_personal_published_notice_entries(  # type: ignore[arg-type]
                entries=(entry(campus_label="춘천"),),
                preference=None,
            )

    def test_projects_one_exact_all_day_publication_event(self) -> None:
        item = entry(summary="등록, 안내; 확인\\필수")

        body = serialize_published_notice_calendar_ics(
            calendar_name="강원대학교 공지",
            entries=(item,),
        )

        self.assertTrue(body.startswith(b"BEGIN:VCALENDAR\r\n"))
        self.assertTrue(body.endswith(b"END:VCALENDAR\r\n"))
        blocks = event_blocks(body)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(
            blocks[0],
            [
                "BEGIN:VEVENT",
                f"UID:{item.uid}",
                "DTSTAMP:20260816T010203Z",
                "LAST-MODIFIED:20260816T010203Z",
                "SEQUENCE:0",
                "DTSTART;VALUE=DATE:20260831",
                "DTEND;VALUE=DATE:20260901",
                r"SUMMARY:등록\, 안내\; 확인\\필수",
                "DESCRIPTION:https://www.kangwon.ac.kr/ko/bbs/720/"
                "detail.do?pstSn=9199",
                "URL:https://www.kangwon.ac.kr/ko/bbs/720/"
                "detail.do?pstSn=9199",
                "END:VEVENT",
            ],
        )
        self.assertNotIn("TZID", "\n".join(blocks[0]))
        self.assertNotIn("STATUS:CANCELLED", unfolded_lines(body))
        self.assertNotIn("METHOD:CANCEL", unfolded_lines(body))

    def test_month_year_and_leap_boundaries_use_exclusive_next_day(self) -> None:
        cases = (
            ("2026-08-31", "DTEND;VALUE=DATE:20260901"),
            ("2026-12-31", "DTEND;VALUE=DATE:20270101"),
            ("2028-02-29", "DTEND;VALUE=DATE:20280301"),
        )

        for index, (start_date, expected_end) in enumerate(cases, start=1):
            with self.subTest(start_date=start_date):
                body = serialize_published_notice_calendar_ics(
                    calendar_name="Boundary",
                    entries=(
                        entry(
                            notice_id=str(9200 + index),
                            summary=f"Boundary {index}",
                            start_date=start_date,
                        ),
                    ),
                )
                self.assertIn(expected_end, unfolded_lines(body))

        with self.assertRaises(PublishedNoticeIcsError):
            serialize_published_notice_calendar_ics(
                calendar_name="Invalid",
                entries=(replace(entry(), start_date="2026-02-30"),),
            )
        with self.assertRaises(PublishedNoticeIcsError):
            serialize_published_notice_calendar_ics(
                calendar_name="Overflow",
                entries=(replace(entry(), start_date="9999-12-31"),),
            )

    def test_hostile_calendar_name_is_one_escaped_folded_text_property(self) -> None:
        long_suffix = " ".join(["한글공지"] * 45)
        long_summary = "등록, 확인; 경로\\안내 " + long_suffix
        body = serialize_published_notice_calendar_ics(
            calendar_name=(
                "학사, 공지; 확인\\필수\r\n"
                "X-NOTICEPILOT-INJECTED:TRUE\x00\x7f\x85"
            ),
            entries=(entry(summary=long_summary),),
        )

        physical_lines = [line for line in body.split(b"\r\n") if line]
        self.assertTrue(all(len(line) <= 75 for line in physical_lines))
        lines = unfolded_lines(body)
        self.assertIn(
            r"X-WR-CALNAME:학사\, 공지\; 확인\\필수\n"
            "X-NOTICEPILOT-INJECTED:TRUE",
            lines,
        )
        self.assertFalse(any(line.startswith("X-NOTICEPILOT-INJECTED:") for line in lines))
        self.assertIn(
            r"SUMMARY:등록\, 확인\; 경로\\안내 " + long_suffix,
            lines,
        )
        for control in (b"\x00", b"\x7f", b"\xc2\x85"):
            self.assertNotIn(control, body)

    def test_sorting_and_bytes_are_deterministic_across_input_order(self) -> None:
        items = (
            entry(
                board_id="721",
                notice_id="8002",
                summary="Later",
                start_date="2026-09-01",
            ),
            entry(
                board_id="720",
                notice_id="9002",
                summary="Same day A",
                start_date="2026-08-30",
            ),
            entry(
                board_id="721",
                notice_id="8001",
                summary="Same day B",
                start_date="2026-08-30",
            ),
        )
        rendered = [
            serialize_published_notice_calendar_ics(
                calendar_name="Deterministic",
                entries=permutation,
            )
            for permutation in permutations(items)
        ]

        self.assertTrue(all(body == rendered[0] for body in rendered))
        actual_uids = [
            next(line.removeprefix("UID:") for line in block if line.startswith("UID:"))
            for block in event_blocks(rendered[0])
        ]
        expected_uids = sorted((items[1].uid, items[2].uid)) + [items[0].uid]
        self.assertEqual(actual_uids, expected_uids)

    def test_duplicate_identity_or_uid_fails_closed(self) -> None:
        item = entry()

        with self.assertRaises(PublishedNoticeIcsError):
            serialize_published_notice_calendar_ics(
                calendar_name="Duplicate",
                entries=(item, item),
            )
        with self.assertRaises(PublishedNoticeIcsError):
            serialize_published_notice_calendar_ics(
                calendar_name="Corrupt UID",
                entries=(
                    entry(),
                    replace(
                        entry(board_id="721", notice_id="8199"),
                        uid=item.uid,
                    ),
                ),
            )

    def test_updated_entry_preserves_uid_and_changes_revision_properties(self) -> None:
        original = entry()
        updated = entry(
            summary="Corrected notice",
            start_date="2026-09-02",
            source_host="kangwon.ac.kr",
            sequence=3,
            first_observed_at="2026-08-16T01:02:03Z",
            last_observed_at="2026-08-18T04:05:06Z",
            last_changed_at="2026-08-18T04:05:06Z",
        )

        first = event_blocks(
            serialize_published_notice_calendar_ics(
                calendar_name="Revision",
                entries=(original,),
            )
        )[0]
        second = event_blocks(
            serialize_published_notice_calendar_ics(
                calendar_name="Revision",
                entries=(updated,),
            )
        )[0]

        self.assertEqual(original.uid, updated.uid)
        self.assertIn(f"UID:{original.uid}", first)
        self.assertIn(f"UID:{original.uid}", second)
        self.assertIn("SEQUENCE:0", first)
        self.assertIn("SEQUENCE:3", second)
        self.assertIn("DTSTAMP:20260818T040506Z", second)
        self.assertIn("LAST-MODIFIED:20260818T040506Z", second)
        self.assertIn("DTSTART;VALUE=DATE:20260902", second)
        self.assertIn("DTEND;VALUE=DATE:20260903", second)
        self.assertIn("SUMMARY:Corrected notice", second)
        self.assertIn(
            "URL:https://kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9199",
            second,
        )

    def test_empty_feed_is_deterministic_and_arguments_fail_closed(self) -> None:
        first = serialize_published_notice_calendar_ics(
            calendar_name="Empty",
            entries=(),
        )
        second = serialize_published_notice_calendar_ics(
            calendar_name="Empty",
            entries=[],
        )

        self.assertEqual(first, second)
        self.assertEqual(event_blocks(first), [])
        with self.assertRaises(PublishedNoticeIcsError):
            serialize_published_notice_calendar_ics(  # type: ignore[arg-type]
                calendar_name=7,
                entries=(),
            )
        with self.assertRaises(PublishedNoticeIcsError):
            serialize_published_notice_calendar_ics(  # type: ignore[arg-type]
                calendar_name="Invalid entries",
                entries="not entries",
            )
        with self.assertRaises(PublishedNoticeIcsError):
            serialize_published_notice_calendar_ics(  # type: ignore[arg-type]
                calendar_name="Invalid item",
                entries=({},),
            )


if __name__ == "__main__":
    unittest.main()
