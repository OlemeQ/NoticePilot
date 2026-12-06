from __future__ import annotations
import unittest
from noticepilot_direct_feed_ics import DirectFeedEvent, serialize_direct_feed_ics


class DirectFeedIcsTests(unittest.TestCase):
    def test_all_day_event_uses_exclusive_end_and_stable_uid(self) -> None:
        event = DirectFeedEvent("evt_" + "a" * 32, 2, "한국어, 제목", None, None, True, "2026-08-01", "2026-08-01", None, None, "2026-07-27T00:00:00Z")
        body = serialize_direct_feed_ics(calendar_name="학사 일정", events=(event,))
        self.assertIn(b"UID:evt_" + b"a" * 32 + b"@noticepilot\r\n", body)
        self.assertIn(b"DTEND;VALUE=DATE:20260802\r\n", body)
        self.assertTrue(body.endswith(b"\r\n"))

    def test_revision_metadata_and_timed_values_are_deterministic_utc(self) -> None:
        event = DirectFeedEvent(
            "evt_" + "b" * 32,
            7,
            "Timed event",
            None,
            None,
            False,
            None,
            None,
            "2026-08-01T09:00:00+09:00",
            "2026-08-01T10:00:00+09:00",
            "2026-07-27T00:00:00+09:00",
        )

        first = serialize_direct_feed_ics(calendar_name="Academic", events=(event,))
        second = serialize_direct_feed_ics(calendar_name="Academic", events=(event,))

        self.assertEqual(first, second)
        self.assertIn(b"SEQUENCE:7\r\n", first)
        self.assertIn(b"DTSTAMP:20260726T150000Z\r\n", first)
        self.assertIn(b"LAST-MODIFIED:20260726T150000Z\r\n", first)
        self.assertIn(b"DTSTART:20260801T000000Z\r\n", first)
        self.assertIn(b"DTEND:20260801T010000Z\r\n", first)

    def test_long_korean_content_is_folded_on_utf8_boundaries(self) -> None:
        event = DirectFeedEvent(
            "evt_" + "c" * 32,
            0,
            "학사 일정 " * 40,
            None,
            None,
            True,
            "2026-08-01",
            "2026-08-01",
            None,
            None,
            "2026-07-27T00:00:00Z",
        )

        body = serialize_direct_feed_ics(calendar_name="Academic", events=(event,))

        physical_lines = [line for line in body.split(b"\r\n") if line]
        self.assertTrue(all(len(line) <= 75 for line in physical_lines))
        self.assertIn("SUMMARY:".encode(), body)

    def test_text_fields_strip_control_characters_before_escaping(self) -> None:
        event = DirectFeedEvent(
            "evt_" + "d" * 32,
            0,
            "Safe\x00\x7f\x85 title\r\nInjected",
            None,
            None,
            True,
            "2026-08-01",
            "2026-08-01",
            None,
            None,
            "2026-07-27T00:00:00Z",
        )

        body = serialize_direct_feed_ics(calendar_name="Academic", events=(event,))

        self.assertNotIn(b"\x00", body)
        self.assertIn(b"SUMMARY:Safe title\\nInjected\r\n", body)
