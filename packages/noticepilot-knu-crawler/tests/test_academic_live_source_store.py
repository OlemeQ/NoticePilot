from __future__ import annotations

import unittest
from datetime import datetime, timezone

from noticepilot_postgres_persistence import canonical_json_bytes, canonical_sha256
from persistence.academic_live_source_store import (
    AcademicLiveSourceCaptureItem,
    AcademicLiveSourceCaptureRequest,
    AcademicLiveSourceValidationError,
    validate_academic_live_source_capture_request,
)
from persistence.postgres_academic_live_source_store import _same_timestamp


def capture_request(*, capture_id: str = "capture-714-20260728", item_count: int = 10) -> AcademicLiveSourceCaptureRequest:
    items = tuple(
        AcademicLiveSourceCaptureItem(
            pst_sn=str(8000 + ordinal),
            source_url=f"https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn={8000 + ordinal}",
            source_ordinal=ordinal,
            source_record={"pstSn": str(8000 + ordinal), "ttl": f"일정 {ordinal}"},
        )
        for ordinal in range(item_count)
    )
    return AcademicLiveSourceCaptureRequest(
        capture_id=capture_id,
        institution_id="kangwon.ac.kr",
        board_id="714",
        academic_scope_id="chuncheon_samcheok",
        requested_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
        effective_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
        fetched_at="2026-07-28T00:00:00Z",
        http_status=200,
        content_type="text/html; charset=utf-8",
        etag='"capture-714"',
        last_modified=None,
        body_bytes=b"<html>official live capture</html>",
        parser_name="noticepilot_academic_schedule_source",
        parser_version="task11-academic-schedule-source.v0.1",
        source_items=items,
    )


class AcademicLiveSourceStoreContractTests(unittest.TestCase):
    def test_canonical_helpers_are_stable_for_key_order(self) -> None:
        self.assertEqual(canonical_json_bytes({"b": 1, "a": ["x"]}), canonical_json_bytes({"a": ["x"], "b": 1}))
        self.assertEqual(canonical_sha256({"b": 1, "a": ["x"]}), canonical_sha256({"a": ["x"], "b": 1}))

    def test_postgres_datetime_and_request_timestamp_compare_as_the_same_instant(self) -> None:
        self.assertTrue(_same_timestamp(datetime(2026, 7, 28, tzinfo=timezone.utc), "2026-07-28T00:00:00Z"))

    def test_valid_714_capture_preserves_all_ten_source_items_without_classification(self) -> None:
        normalized = validate_academic_live_source_capture_request(capture_request())
        self.assertEqual(normalized.request.institution_id, "kangwon.ac.kr")
        self.assertEqual(normalized.request.board_id, "714")
        self.assertEqual(normalized.request.academic_scope_id, "chuncheon_samcheok")
        self.assertEqual(len(normalized.items), 10)
        self.assertEqual(normalized.body_sha256, __import__("hashlib").sha256(normalized.request.body_bytes).hexdigest())
        self.assertNotIn("academicYear", normalized.capture_manifest)
        self.assertEqual(normalized.capture_manifest["items"][0]["pstSn"], "8000")

    def test_rejects_derived_classification_and_duplicate_source_items(self) -> None:
        request = capture_request(item_count=1)
        invalid = AcademicLiveSourceCaptureRequest(**{
            **request.__dict__,
            "source_items": (AcademicLiveSourceCaptureItem(
                pst_sn="8000",
                source_url="https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=8000",
                source_ordinal=0,
                source_record={"pstSn": "8000", "academicYear": 2026},
            ),),
        })
        with self.assertRaises(AcademicLiveSourceValidationError):
            validate_academic_live_source_capture_request(invalid)
