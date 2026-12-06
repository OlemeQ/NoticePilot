from __future__ import annotations

import unittest

from noticepilot_academic_live_source_capture_adapter import capture_request_from_parser_records
from persistence.academic_live_source_store import validate_academic_live_source_capture_request


class AcademicLiveSourceCaptureAdapterTests(unittest.TestCase):
    def test_parser_result_adapter_drops_provisional_classification(self) -> None:
        request = capture_request_from_parser_records(
            capture_id="capture-parser-714", board_id="714",
            requested_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
            effective_url="https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
            fetched_at="2026-07-28T00:00:00Z", http_status=200,
            content_type="text/html", etag=None, last_modified=None, body_bytes=b"source bytes",
            parser_name="parser", parser_version="v0.1",
            records=[{
                "source_item_id": "9001",
                "source_url": "https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=9001",
                "academic_year": 2026,
                "search_year": 2027,
                "authority_status": "unresolved",
                "publishable": False,
                "raw_source_item": {"pstSn": "9001", "ttl": "source-native title"},
            }],
        )
        normalized = validate_academic_live_source_capture_request(request)
        self.assertEqual(normalized.items[0]["sourceRecord"], {"pstSn": "9001", "ttl": "source-native title"})
        self.assertNotIn("academicYear", normalized.capture_manifest)
        self.assertNotIn("searchYear", normalized.capture_manifest)
