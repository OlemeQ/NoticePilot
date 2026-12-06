from __future__ import annotations

import unittest

from noticepilot_academic_live_source_adapters import (
    AcademicLiveSourceAdapterError,
    AcademicLiveSourceParseFailure,
    AcademicYearCohortAuthority,
    parse_academic_schedule_source,
    parse_academic_schedule_source_batch,
)


PARENT = AcademicYearCohortAuthority(
    academic_year=2026,
    parent_document_sha256="fda08ec20952def1617595f83aefa5c75cf34877a118939a4daf99d89625953e",
)


def source_html(*records: str) -> str:
    return "<script>" + "".join(f"scheduleData.push({record});" for record in records) + "</script>"


class AcademicLiveSourceAdapterTests(unittest.TestCase):
    def test_batch_parser_keeps_valid_records_and_redacts_invalid_source_item(self) -> None:
        html = source_html(
            '{"pstSn":24,"ttl":"1학기 개강","etc1Cn":"2026.03.03","etc2Cn":"00:00","etc3Cn":"2026.03.03","etc4Cn":"00:00"}',
            '{"pstSn":25,"ttl":"종료일 오류","etc1Cn":"2026.03.10","etc2Cn":"00:00","etc3Cn":"2026.03.01","etc4Cn":"00:00"}',
            '{"pstSn":26,"ttl":"종강","etc1Cn":"2026.06.20","etc2Cn":"00:00","etc3Cn":"2026.06.20","etc4Cn":"00:00"}',
        )

        batch = parse_academic_schedule_source_batch(
            html,
            board="714",
            search_year=2026,
            parent_authority=PARENT,
            observed_at="2026-07-29T00:00:00Z",
        )

        self.assertEqual([record.source_item_id for record in batch.records], ["24", "26"])
        self.assertEqual(batch.failures, (
            AcademicLiveSourceParseFailure("25", "invalid_source_record"),
        ))

    def test_batch_parser_preserves_strict_page_and_authority_validation(self) -> None:
        valid_html = source_html(
            '{"pstSn":"80","ttl":"1학기 개강","etc1Cn":"2026-03-03","etc2Cn":"00:00","etc3Cn":"2026-03-03","etc4Cn":"00:00"}',
        )

        with self.assertRaises(AcademicLiveSourceAdapterError):
            parse_academic_schedule_source_batch(
                "<html></html>", board="714", search_year=2026, parent_authority=PARENT,
                observed_at="2026-07-29T00:00:00Z",
            )
        with self.assertRaises(AcademicLiveSourceAdapterError):
            parse_academic_schedule_source_batch(
                valid_html, board="720", search_year=2026, parent_authority=PARENT,
                observed_at="2026-07-29T00:00:00Z",
            )
        with self.assertRaises(AcademicLiveSourceAdapterError):
            parse_academic_schedule_source_batch(
                valid_html, board="714", search_year=2026, parent_authority=object(),
                observed_at="2026-07-29T00:00:00Z",
            )

    def test_strict_parser_still_raises_for_malformed_item_in_a_page(self) -> None:
        html = source_html(
            '{"pstSn":24,"ttl":"1학기 개강","etc1Cn":"2026.03.03","etc2Cn":"00:00","etc3Cn":"2026.03.03","etc4Cn":"00:00"}',
            '{"pstSn":25,"ttl":"종료일 오류","etc1Cn":"2026.03.10","etc2Cn":"00:00","etc3Cn":"2026.03.01","etc4Cn":"00:00"}',
        )

        with self.assertRaises(AcademicLiveSourceAdapterError):
            parse_academic_schedule_source(
                html, board="714", search_year=2026, parent_authority=PARENT,
                observed_at="2026-07-29T00:00:00Z",
            )

    def test_batch_records_match_strict_parser_for_valid_page(self) -> None:
        html = source_html(
            '{"pstSn":"80","ttl":"1학기 개강","etc1Cn":"2026-03-03","etc2Cn":"00:00","etc3Cn":"2026-03-03","etc4Cn":"00:00","dataSttsCd":"Y"}',
            '{pstSn: 81, ttl: "종강".replace(/\'/g, "\\\\\'"), cd1Vl: 2026, etc1Cn: "2026.06.20", etc2Cn: "00:00", etc3Cn: "2026.06.20", etc4Cn: "00:00", etc5Cn: "", dataSttsCd: "A"}',
        )

        strict_records = parse_academic_schedule_source(
            html, board="714", search_year=2026, parent_authority=PARENT,
            observed_at="2026-07-29T00:00:00Z",
        )
        batch = parse_academic_schedule_source_batch(
            html, board="714", search_year=2026, parent_authority=PARENT,
            observed_at="2026-07-29T00:00:00Z",
        )

        self.assertEqual(batch.records, strict_records)
        self.assertEqual(batch.failures, ())

    def test_714_record_keeps_source_native_identity_and_parent_cohort(self) -> None:
        records = parse_academic_schedule_source(
            source_html('{"pstSn":"80","ttl":"1학기 개강","etc1Cn":"2026-03-03","etc2Cn":"00:00","etc3Cn":"2026-03-03","etc4Cn":"00:00","dataSttsCd":"Y"}'),
            board="714",
            search_year=2027,
            parent_authority=PARENT,
            observed_at="2026-07-28T00:00:00Z",
        )

        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.source_registry_id, "kangwon:academic-calendar:714")
        self.assertEqual(record.source_item_id, "80")
        self.assertEqual(record.source_identity, "kangwon:714:80")
        self.assertEqual(record.academic_scope_id, "chuncheon_samcheok")
        self.assertEqual(record.academic_year, 2026)
        self.assertEqual(record.search_year, 2027)
        self.assertEqual(record.normalized_start, "2026-03-03")
        self.assertEqual(record.normalized_end, "2026-03-03")
        self.assertEqual(record.authority_status, "unresolved")
        self.assertFalse(record.publishable)
        self.assertIsNone(record.subscription_bundle)

    def test_873_record_maps_to_gangneung_wonju_without_title_or_date_identity(self) -> None:
        records = parse_academic_schedule_source(
            source_html('{"pstSn":"25","ttl":"동일 제목","etc1Cn":"2027-01-15","etc2Cn":"00:00","etc3Cn":"2027-01-15","etc4Cn":"00:00","dataSttsCd":"Y"}'),
            board="873",
            search_year=2026,
            parent_authority=PARENT,
            observed_at="2026-07-28T00:00:00Z",
        )

        self.assertEqual(records[0].source_identity, "kangwon:873:25")
        self.assertEqual(records[0].academic_scope_id, "gangneung_wonju")
        self.assertEqual(records[0].academic_year, 2026)

    def test_parses_the_official_javascript_object_literal_shape_without_evaluating_it(self) -> None:
        records = parse_academic_schedule_source(
            source_html("{pstSn: '80', ttl: '1학기 개강', cd1Vl: '2026', etc1Cn: '2026.03.03', etc2Cn: '00:00', etc3Cn: '2026.03.03', etc4Cn: '00:00', etc5Cn: '', dataSttsCd: 'Y'}"),
            board="714",
            search_year=2026,
            parent_authority=PARENT,
            observed_at="2026-07-28T00:00:00Z",
        )

        self.assertEqual(records[0].source_identity, "kangwon:714:80")
        self.assertEqual(records[0].normalized_start, "2026-03-03")

    def test_parses_unquoted_numeric_identifiers_and_double_quoted_source_values(self) -> None:
        records = parse_academic_schedule_source(
            source_html('{pstSn: 80, ttl: "1학기 개강".replace(/\'/g, "\\\\\'"), cd1Vl: 2026, etc1Cn: "2026.03.03", etc2Cn: "00:00", etc3Cn: "2026.03.03", etc4Cn: "00:00", etc5Cn: "", dataSttsCd: "A"}'),
            board="714",
            search_year=2026,
            parent_authority=PARENT,
            observed_at="2026-07-28T00:00:00Z",
        )

        self.assertEqual(records[0].source_item_id, "80")
        self.assertEqual(records[0].source_identity, "kangwon:714:80")

    def test_rejects_missing_source_identity_and_malformed_dates_before_persistence(self) -> None:
        cases = (
            '{"ttl":"missing identity","etc1Cn":"2026-03-03","etc2Cn":"00:00","etc3Cn":"2026-03-03","etc4Cn":"00:00","dataSttsCd":"Y"}',
            '{"pstSn":"80","ttl":"bad date","etc1Cn":"2026-99-99","etc2Cn":"00:00","etc3Cn":"2026-03-03","etc4Cn":"00:00","dataSttsCd":"Y"}',
        )
        for record in cases:
            with self.subTest(record=record):
                with self.assertRaises(AcademicLiveSourceAdapterError):
                    parse_academic_schedule_source(
                        source_html(record),
                        board="714",
                        search_year=2026,
                        parent_authority=PARENT,
                        observed_at="2026-07-28T00:00:00Z",
                    )

    def test_rejects_unknown_source_shape_and_unsupported_board(self) -> None:
        with self.assertRaises(AcademicLiveSourceAdapterError):
            parse_academic_schedule_source("<html></html>", board="714", search_year=2026, parent_authority=PARENT, observed_at="2026-07-28T00:00:00Z")
        with self.assertRaises(AcademicLiveSourceAdapterError):
            parse_academic_schedule_source(source_html('{"pstSn":"80","ttl":"title","etc1Cn":"2026-03-03","etc2Cn":"00:00","etc3Cn":"2026-03-03","etc4Cn":"00:00","dataSttsCd":"Y"}'), board="720", search_year=2026, parent_authority=PARENT, observed_at="2026-07-28T00:00:00Z")
