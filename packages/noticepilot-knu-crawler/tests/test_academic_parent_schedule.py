from __future__ import annotations

import copy
import unittest
from pathlib import Path

from noticepilot_academic_parent_schedule import (
    AcademicParentScheduleValidationError,
    load_academic_parent_schedule,
    parent_row_id,
)
from noticepilot_postgres_persistence import canonical_sha256


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "configs" / "academic_parent_schedules" / "knu_2026_academic_calendar.v0.1.json"


class AcademicParentScheduleTests(unittest.TestCase):
    def test_loads_verified_parent_document_without_pdf_fixture(self) -> None:
        schedule = load_academic_parent_schedule(FIXTURE)
        document = schedule["parentDocument"]
        self.assertEqual(document["parentDocumentId"], "knu-academic-calendar-2026")
        self.assertEqual(document["academicYear"], 2026)
        self.assertEqual(document["sha256"], "fda08ec20952def1617595f83aefa5c75cf34877a118939a4daf99d89625953e")
        self.assertTrue(document["containsNextCalendarYearContinuation"])
        self.assertTrue(document["officialDownloadUrl"].startswith("https://german.kangwon.ac.kr/"))

    def test_parent_rows_are_deterministic_fingerprinted_and_global(self) -> None:
        schedule = load_academic_parent_schedule(FIXTURE)
        row = next(item for item in schedule["rows"] if item["semanticEventCode"] == "spring_registration")
        expected_id = parent_row_id(schedule["parentDocument"]["parentDocumentId"], row)
        self.assertEqual(row["parentRowId"], expected_id)
        self.assertEqual(row["scopeEvidence"], "parent_document_global")
        material = {key: value for key, value in row.items() if key not in {"parentRowId", "rowFingerprintSha256"}}
        self.assertEqual(row["rowFingerprintSha256"], canonical_sha256(material))

    def test_2027_occurrence_uses_parent_membership_not_calendar_year_inference(self) -> None:
        schedule = load_academic_parent_schedule(FIXTURE)
        january_2027 = next(item for item in schedule["rows"] if item["normalizedStart"] == "2027-01-28")
        self.assertEqual(january_2027["normalizedTitle"], "1학기 예비 수강신청")
        self.assertEqual(schedule["parentDocument"]["academicYear"], 2026)
        self.assertNotEqual(january_2027["normalizedStart"][:4], str(schedule["parentDocument"]["academicYear"]))

    def test_parent_fixture_preserves_verified_rows_and_ambiguous_warning(self) -> None:
        schedule = load_academic_parent_schedule(FIXTURE)
        self.assertEqual(next(row for row in schedule["rows"] if row["sourceOrdinal"] == 1)["normalizedStart"], "2026-02-23")
        self.assertEqual(next(row for row in schedule["rows"] if row["sourceOrdinal"] == 6)["normalizedStart"], "2026-08-12")
        winter = next(row for row in schedule["rows"] if row["semanticEventCode"] == "winter_session")
        self.assertEqual(winter["normalizedStart"], "2026-12-24")
        self.assertIn("ambiguous_term_evidence", winter["warningCodes"])

    def test_rejects_invalid_date_range_and_tampered_fingerprint(self) -> None:
        schedule = load_academic_parent_schedule(FIXTURE)
        invalid_range = copy.deepcopy(schedule)
        invalid_range["rows"][0]["normalizedEnd"] = "2026-01-01"
        with self.assertRaises(AcademicParentScheduleValidationError):
            load_academic_parent_schedule(invalid_range)
        tampered = copy.deepcopy(schedule)
        tampered["rows"][0]["rowFingerprintSha256"] = "0" * 64
        with self.assertRaises(AcademicParentScheduleValidationError):
            load_academic_parent_schedule(tampered)

    def test_rejects_malformed_warning_code_with_domain_error(self) -> None:
        schedule = load_academic_parent_schedule(FIXTURE)
        malformed = copy.deepcopy(schedule)
        malformed["rows"][0]["warningCodes"] = [["ambiguous_term_evidence"]]
        with self.assertRaises(AcademicParentScheduleValidationError):
            load_academic_parent_schedule(malformed)


if __name__ == "__main__":
    unittest.main()
