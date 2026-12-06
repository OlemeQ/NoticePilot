from __future__ import annotations

import unittest
from dataclasses import replace

from noticepilot_published_notice_calendar import (
    PUBLISHED_ENTRY_SCHEMA,
    PublishedNoticeCalendarEntry,
    derive_published_notice_uid,
)
from noticepilot_published_notice_campus import classify_published_notice_campus


try:
    from noticepilot_published_notice_deduplication import (
        PublishedNoticeDeduplicationError,
        normalize_published_notice_dedupe_title,
        suppress_published_notice_duplicates,
    )
except ModuleNotFoundError:
    PublishedNoticeDeduplicationError = None
    normalize_published_notice_dedupe_title = None
    suppress_published_notice_duplicates = None


INSTITUTION_ID = "kangwon.ac.kr"
OBSERVED_AT = "2026-08-22T00:00:00Z"


def entry(
    board_id: str,
    notice_id: str,
    summary: str,
    *,
    start_date: str = "2026-08-20",
    campus_label: object = "춘천",
) -> PublishedNoticeCalendarEntry:
    return PublishedNoticeCalendarEntry(
        schema_version=PUBLISHED_ENTRY_SCHEMA,
        institution_id=INSTITUTION_ID,
        board_id=board_id,
        notice_id=notice_id,
        uid=derive_published_notice_uid(INSTITUTION_ID, board_id, notice_id),
        summary=summary,
        start_date=start_date,
        source_url=(
            f"https://www.kangwon.ac.kr/ko/bbs/{board_id}/detail.do"
            f"?pstSn={notice_id}"
        ),
        sequence=0,
        first_observed_at=OBSERVED_AT,
        last_observed_at=OBSERVED_AT,
        last_changed_at=OBSERVED_AT,
        campus=classify_published_notice_campus(campus_label),
    )


@unittest.skipIf(
    suppress_published_notice_duplicates is None,
    "published-notice deduplication is not implemented",
)
class PublishedNoticeDeduplicationTests(unittest.TestCase):
    def test_corrupt_manual_entry_fails_with_only_the_stable_error(self) -> None:
        general = entry("504", "5300", "학생 행사")
        preferred = entry("715", "7300", "학생 행사")

        for corrupt in (
            replace(general, notice_id="not-numeric"),
            replace(general, notice_id=5300),
        ):
            with self.subTest(notice_id=corrupt.notice_id):
                with self.assertRaises(PublishedNoticeDeduplicationError) as raised:
                    suppress_published_notice_duplicates((corrupt, preferred))
                self.assertEqual(raised.exception.code, "deduplication_invalid")

    def test_title_normalization_is_minimal_and_removes_at_most_one_leading_label(self) -> None:
        cases = {
            "  [일반공지]  학생\t축제  ": "학생 축제",
            "[행사안내] 학생 축제": "학생 축제",
            "[장학공지] 학생 축제": "학생 축제",
            "[일반공지] [행사안내] 학생 축제": "[행사안내] 학생 축제",
            "[일반공지] 학생 축제 수정": "학생 축제 수정",
            "학생 축제 연장": "학생 축제 연장",
            "학생 축제 재공지": "학생 축제 재공지",
        }

        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(
                    normalize_published_notice_dedupe_title(source),
                    expected,
                )

    def test_only_approved_preferred_boards_suppress_matching_504(self) -> None:
        source = (
            entry("504", "5001", "[일반공지] 학생 축제"),
            entry("715", "7001", "[행사안내] 학생 축제"),
            entry("721", "7201", "[장학공지] 학생 축제"),
            entry("504", "5002", "독립 일반공지"),
        )

        result = suppress_published_notice_duplicates(source)

        self.assertEqual(
            tuple((item.board_id, item.notice_id) for item in result.entries),
            (("504", "5002"), ("715", "7001"), ("721", "7201")),
        )
        self.assertEqual(
            result.suppressed_identities,
            ((INSTITUTION_ID, "504", "5001"),),
        )
        self.assertEqual(source[0].summary, "[일반공지] 학생 축제")
        self.assertEqual(source[0].sequence, 0)

    def test_date_full_companion_revision_words_and_unapproved_pairs_do_not_merge(self) -> None:
        baseline = entry("504", "5100", "학생 지원")
        values = (
            baseline,
            entry("715", "7100", "학생 지원", start_date="2026-08-21"),
            entry("715", "7101", "학생 지원", campus_label="춘천캠퍼스"),
            entry("715", "7102", "학생 지원 수정"),
            entry("721", "7202", "학생 지원 연장"),
            entry("721", "7203", "학생 지원 재공지"),
            entry("717", "7300", "학생 지원"),
            entry("719", "7400", "학생 지원"),
            entry("720", "7500", "학생 지원"),
            entry("715", "7103", "동일 전문 공지"),
            entry("715", "7104", "동일 전문 공지"),
            entry("721", "7204", "동일 전문 공지"),
        )

        first = suppress_published_notice_duplicates(values)
        second = suppress_published_notice_duplicates(tuple(reversed(values)))

        self.assertEqual(first.suppressed_identities, ())
        self.assertEqual(second.suppressed_identities, ())
        self.assertEqual(first.entries, second.entries)
        self.assertEqual(len(first.entries), len(values))

    def test_complete_companion_including_source_label_is_part_of_the_key(self) -> None:
        general = entry("504", "5200", "학생 행사", campus_label="춘천")
        preferred = entry("715", "7200", "학생 행사", campus_label="춘천캠퍼스")

        result = suppress_published_notice_duplicates((general, preferred))

        self.assertEqual(len(result.entries), 2)
        self.assertEqual(result.suppressed_identities, ())
        self.assertNotEqual(general.campus.source_label, preferred.campus.source_label)


class PublishedNoticeDeduplicationRedTest(unittest.TestCase):
    def test_module_exists(self) -> None:
        self.assertIsNotNone(
            suppress_published_notice_duplicates,
            "noticepilot_published_notice_deduplication is missing",
        )


if __name__ == "__main__":
    unittest.main()
