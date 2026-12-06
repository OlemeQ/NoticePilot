from __future__ import annotations

import unittest

from noticepilot_published_notice_campus import (
    CAMPUS_COMPANION_SCHEMA_VERSION,
    CAMPUS_PREFERENCE_SCHEMA_VERSION,
    PHYSICAL_CAMPUS_ORDER,
    PublishedNoticeCampusCompanion,
    PublishedNoticeCampusError,
    PublishedNoticeCampusPreference,
    classify_published_notice_campus,
    format_published_notice_summary,
    published_notice_matches_campus_preference,
)


class PublishedNoticeCampusClassificationTests(unittest.TestCase):
    def test_classifies_specific_labels_in_fixed_physical_order(self) -> None:
        companion = classify_published_notice_campus("도계 / 춘천 삼척")

        self.assertEqual(
            companion,
            PublishedNoticeCampusCompanion(
                schema_version=CAMPUS_COMPANION_SCHEMA_VERSION,
                scope="specific",
                campuses=("chuncheon", "samcheok", "dogye"),
                source_label="도계 / 춘천 삼척",
            ),
        )

    def test_classifies_explicit_or_complete_physical_scope_as_all(self) -> None:
        for label in (
            "ALL",
            "전체 캠퍼스",
            "도계 원주 춘천 삼척",
        ):
            with self.subTest(label=label):
                companion = classify_published_notice_campus(label)
                self.assertEqual(companion.scope, "all")
                self.assertEqual(companion.campuses, PHYSICAL_CAMPUS_ORDER)

    def test_empty_and_unrecognized_labels_remain_distinct_unknown_evidence(self) -> None:
        empty = classify_published_notice_campus("   ")
        unrecognized = classify_published_notice_campus("미래캠퍼스")

        self.assertEqual(empty.scope, "unknown")
        self.assertEqual(empty.campuses, ())
        self.assertIsNone(empty.source_label)
        self.assertEqual(unrecognized.scope, "unknown")
        self.assertEqual(unrecognized.campuses, ())
        self.assertEqual(unrecognized.source_label, "미래캠퍼스")

    def test_rejects_non_text_control_and_overlong_source_labels(self) -> None:
        for invalid in (17, "춘천\n삼척", "가" * 121):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(
                    PublishedNoticeCampusError,
                    "^campus_invalid$",
                ):
                    classify_published_notice_campus(invalid)


class PublishedNoticeCampusInvariantTests(unittest.TestCase):
    def test_companion_rejects_scope_and_campus_invariant_violations(self) -> None:
        invalid_values = (
            ("specific", (), "춘천"),
            ("specific", ("samcheok", "chuncheon"), "춘천 삼척"),
            ("specific", PHYSICAL_CAMPUS_ORDER, "모든 실제 캠퍼스"),
            ("all", ("chuncheon",), "전체"),
            ("unknown", ("chuncheon",), None),
            ("unsupported", (), None),
        )

        for scope, campuses, source_label in invalid_values:
            with self.subTest(scope=scope, campuses=campuses):
                with self.assertRaisesRegex(
                    PublishedNoticeCampusError,
                    "^campus_invalid$",
                ):
                    PublishedNoticeCampusCompanion(
                        schema_version=CAMPUS_COMPANION_SCHEMA_VERSION,
                        scope=scope,  # type: ignore[arg-type]
                        campuses=campuses,
                        source_label=source_label,
                    )

    def test_companion_rejects_wrong_schema_and_noncanonical_source_label(self) -> None:
        for schema_version, source_label in (
            ("noticepilot.other.v0.1", "춘천"),
            (CAMPUS_COMPANION_SCHEMA_VERSION, " 춘천 "),
        ):
            with self.subTest(schema_version=schema_version, source_label=source_label):
                with self.assertRaisesRegex(
                    PublishedNoticeCampusError,
                    "^campus_invalid$",
                ):
                    PublishedNoticeCampusCompanion(
                        schema_version=schema_version,
                        scope="specific",
                        campuses=("chuncheon",),
                        source_label=source_label,
                    )

    def test_companion_rejects_source_label_that_disagrees_with_scope(self) -> None:
        invalid_values = (
            ("unknown", (), "춘천"),
            ("specific", ("chuncheon",), "삼척"),
            ("all", PHYSICAL_CAMPUS_ORDER, "춘천"),
        )

        for scope, campuses, source_label in invalid_values:
            with self.subTest(scope=scope, source_label=source_label):
                with self.assertRaisesRegex(
                    PublishedNoticeCampusError,
                    "^campus_invalid$",
                ):
                    PublishedNoticeCampusCompanion(
                        schema_version=CAMPUS_COMPANION_SCHEMA_VERSION,
                        scope=scope,  # type: ignore[arg-type]
                        campuses=campuses,
                        source_label=source_label,
                    )


class PublishedNoticeCampusPreferenceTests(unittest.TestCase):
    def test_strict_personal_preference_preserves_canonical_selection(self) -> None:
        preference = PublishedNoticeCampusPreference(
            schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
            selected_campuses=("chuncheon",),
            include_all=True,
            include_unknown=True,
        )

        self.assertEqual(preference.selected_campuses, ("chuncheon",))

    def test_preference_contract_rejects_noncanonical_or_mistyped_values(self) -> None:
        invalid_values = (
            ("noticepilot.other.v0.1", ("chuncheon",), True, True),
            (CAMPUS_PREFERENCE_SCHEMA_VERSION, (), True, True),
            (
                CAMPUS_PREFERENCE_SCHEMA_VERSION,
                ("samcheok", "chuncheon"),
                True,
                True,
            ),
            (CAMPUS_PREFERENCE_SCHEMA_VERSION, ("unknown",), True, True),
            (CAMPUS_PREFERENCE_SCHEMA_VERSION, ("chuncheon",), 1, True),
        )

        for schema_version, campuses, include_all, include_unknown in invalid_values:
            with self.subTest(schema_version=schema_version, campuses=campuses):
                with self.assertRaisesRegex(
                    PublishedNoticeCampusError,
                    "^preference_invalid$",
                ):
                    PublishedNoticeCampusPreference(
                        schema_version=schema_version,
                        selected_campuses=campuses,
                        include_all=include_all,  # type: ignore[arg-type]
                        include_unknown=include_unknown,
                    )

    def test_chuncheon_personal_policy_includes_matching_all_and_unknown(self) -> None:
        fixtures = (
            ("춘천", True),
            ("춘천 삼척", True),
            ("삼척", False),
            ("도계 강릉", False),
            ("전체", True),
            (None, True),
        )

        for source_label, expected in fixtures:
            with self.subTest(source_label=source_label):
                companion = classify_published_notice_campus(source_label)
                self.assertEqual(
                    published_notice_matches_campus_preference(
                        companion,
                        selected_campuses=("chuncheon",),
                        include_all=True,
                        include_unknown=True,
                    ),
                    expected,
                )

    def test_preference_flags_can_exclude_all_and_unknown(self) -> None:
        for source_label in ("전체", None):
            with self.subTest(source_label=source_label):
                self.assertFalse(
                    published_notice_matches_campus_preference(
                        classify_published_notice_campus(source_label),
                        selected_campuses=("chuncheon",),
                        include_all=False,
                        include_unknown=False,
                    )
                )

    def test_rejects_invalid_preference_arguments(self) -> None:
        companion = classify_published_notice_campus("춘천")
        invalid_preferences = (
            ((), True, True),
            (("unknown",), True, True),
            (("chuncheon", "chuncheon"), True, True),
            (("chuncheon",), 1, True),
            (("chuncheon",), True, None),
        )

        for campuses, include_all, include_unknown in invalid_preferences:
            with self.subTest(
                campuses=campuses,
                include_all=include_all,
                include_unknown=include_unknown,
            ):
                with self.assertRaisesRegex(
                    PublishedNoticeCampusError,
                    "^preference_invalid$",
                ):
                    published_notice_matches_campus_preference(
                        companion,
                        selected_campuses=campuses,
                        include_all=include_all,  # type: ignore[arg-type]
                        include_unknown=include_unknown,  # type: ignore[arg-type]
                    )


class PublishedNoticeCampusSummaryTests(unittest.TestCase):
    def test_formats_exact_specific_all_and_unknown_prefixes(self) -> None:
        fixtures = (
            ("춘천", "공지", "[춘천] 공지"),
            ("삼척 춘천", "공지", "[춘천·삼척] 공지"),
            ("전체", "공지", "[전체] 공지"),
            (None, "공지", "[캠퍼스 확인 필요] 공지"),
        )

        for source_label, title, expected in fixtures:
            with self.subTest(source_label=source_label):
                self.assertEqual(
                    format_published_notice_summary(
                        title,
                        classify_published_notice_campus(source_label),
                    ),
                    expected,
                )

    def test_does_not_duplicate_only_the_same_canonical_prefix(self) -> None:
        chuncheon = classify_published_notice_campus("춘천")
        all_campuses = classify_published_notice_campus("전체")

        self.assertEqual(
            format_published_notice_summary("[춘천] 기존 공지", chuncheon),
            "[춘천] 기존 공지",
        )
        self.assertEqual(
            format_published_notice_summary("[춘천] 기존 공지", all_campuses),
            "[전체] [춘천] 기존 공지",
        )

    def test_rejects_invalid_source_titles_without_truncating_valid_long_text(self) -> None:
        companion = classify_published_notice_campus("춘천")
        for invalid in (None, "", "공지\n주입", "가" * 501):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(
                    PublishedNoticeCampusError,
                    "^summary_invalid$",
                ):
                    format_published_notice_summary(invalid, companion)

        source_title = "가" * 500
        self.assertEqual(
            format_published_notice_summary(source_title, companion),
            "[춘천] " + source_title,
        )


if __name__ == "__main__":
    unittest.main()
