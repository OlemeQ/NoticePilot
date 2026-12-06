from __future__ import annotations

import base64
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "server/python"))


try:
    from published_notice_academic_isolation_fingerprint import (  # noqa: E402
        ACADEMIC_ISOLATION_SCHEMA_VERSION,
        AcademicIsolationFingerprintError,
        build_academic_isolation_fingerprint,
        canonical_length_prefixed_bytes,
        current_academic_isolation_fingerprint,
        load_private_academic_isolation_evidence,
    )
except ImportError:
    ACADEMIC_ISOLATION_SCHEMA_VERSION = None
    AcademicIsolationFingerprintError = RuntimeError
    build_academic_isolation_fingerprint = None
    canonical_length_prefixed_bytes = None
    current_academic_isolation_fingerprint = None
    load_private_academic_isolation_evidence = None

try:
    from published_notice_academic_isolation_fingerprint import (  # noqa: E402
        write_private_academic_isolation_evidence,
    )
except ImportError:
    write_private_academic_isolation_evidence = None


RAW_TOKEN = "raw-academic-capability-token-ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"
RAW_CAPABILITY_URL = f"http://127.0.0.1:18766/calendar/academic/{RAW_TOKEN}.ics"
RAW_POSTGRES_CAPABILITY_URL = (
    f"http://127.0.0.1:18766/calendar/postgres/{RAW_TOKEN}.ics"
)
ICS = (
    b"BEGIN:VCALENDAR\r\n"
    b"PRODID:-//NoticePilot//Academic//EN\r\n"
    + b"".join(
        b"BEGIN:VEVENT\r\n"
        + f"UID:academic-{index}@noticepilot\r\n".encode()
        + b"URL:https://www.kangwon.ac.kr/academic/calendar\r\n"
        + b"END:VEVENT\r\n"
        for index in range(1, 11)
    )
    + b"END:VCALENDAR\r\n"
)


def academic_rows() -> dict[str, list[dict[str, object]]]:
    return {
        "academic_parent_document": [
            {
                "parentDocumentId": "acadparentdoc_" + "a" * 32,
                "academicYear": 2026,
                "documentFingerprintSha256": "1" * 64,
            }
        ],
        "academic_parent_schedule_row": [
            {
                "parentRowId": f"acadparentrow_{index:032x}",
                "sourceOrdinal": index,
                "normalizedTitle": f"학사일정 {index}",
                "normalizedStart": f"2026-{index:02d}-01",
                "rowFingerprintSha256": f"{index:x}" * 64,
            }
            for index in range(1, 13)
        ],
        "academic_public_seed_source": [
            {
                "sourceNoticeId": f"acadparentsrc_{index:032x}",
                "sourcePostId": f"acadparentrow_{index:032x}",
                "contentHash": f"{index:x}" * 64,
            }
            for index in range(1, 11)
        ],
        "academic_live_source_capture": [
            {
                "captureRowId": "acclivecap_" + "b" * 32,
                "boardId": "714",
                "bodySha256": "2" * 64,
            },
            {
                "captureRowId": "acclivecap_" + "c" * 32,
                "boardId": "873",
                "bodySha256": "3" * 64,
            },
        ],
    }


def subscription_rows() -> dict[str, list[dict[str, object]]]:
    profile_id = "subprof_" + "d" * 32
    feed_id = "feed_" + "e" * 32
    return {
        "subscription_profile_revision": [
            {
                "profileId": profile_id,
                "profileRevision": 1,
                "calendarName": "강원대학교 공식 학사일정",
                "profileFingerprintSha256": "4" * 64,
            }
        ],
        "subscription_profile_head": [
            {"profileId": profile_id, "currentRevision": 1, "status": "active"}
        ],
        "subscription_feed": [
            {
                "feedId": feed_id,
                "profileId": profile_id,
                "status": "active",
                "calendarName": "강원대학교 공식 학사일정",
                "tokenHashSha256": "5" * 64,
                "tokenPrefix": None,
            }
        ],
        "academic_direct_feed_registration": [
            {"feedId": feed_id, "profileId": profile_id}
        ],
    }


def event_rows() -> dict[str, list[dict[str, object]]]:
    return {
        "academic_calendar_event_head": [
            {
                "calendarEventId": f"evt_{index:032x}",
                "activeRevisionId": f"evrev_{index:032x}",
                "headGeneration": 1,
                "uid": f"evt_{index:032x}@noticepilot",
                "sequence": 0,
            }
            for index in range(1, 11)
        ]
    }


def qrs_rows() -> dict[str, list[dict[str, object]]]:
    return {
        "academic_authority_source_link": [
            {
                "sourceLinkId": "evsrc_" + "6" * 32,
                "sourceIdentityKey": "kangwon.ac.kr:714:1001",
                "representativeUrl": "https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=1001",
                "linkFingerprintSha256": "6" * 64,
            },
            {
                "sourceLinkId": "evsrc_" + "7" * 32,
                "sourceIdentityKey": "kangwon.ac.kr:873:2001",
                "representativeUrl": "https://www.kangwon.ac.kr/ko/bbs/873/detail.do?pstSn=2001",
                "linkFingerprintSha256": "7" * 64,
            },
        ]
    }


def headers() -> dict[str, str]:
    return {
        "Content-Type": "text/calendar; charset=utf-8",
        "Content-Length": str(len(ICS)),
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }


def calendar_registration() -> dict[str, object]:
    return {
        "name": "강원대학교 공식 학사일정",
        "enabled": True,
        "location": "On My Mac",
        "refreshIntervalSeconds": 300,
        "urlSha256": hashlib.sha256(RAW_CAPABILITY_URL.encode("utf-8")).hexdigest(),
    }


def academic_evidence_payload() -> dict[str, object]:
    return {
        "schemaVersion": "noticepilot.academicIsolationEvidence.v0.1",
        "httpHeaders": headers(),
        "icsBodyBase64": base64.b64encode(ICS).decode("ascii"),
        "calendarRegistration": calendar_registration(),
    }


def build_bundle(**overrides):
    values = {
        "academic_rows": academic_rows(),
        "subscription_rows": subscription_rows(),
        "event_rows": event_rows(),
        "qrs_rows": qrs_rows(),
        "http_headers": headers(),
        "ics_body": ICS,
        "calendar_registration": calendar_registration(),
    }
    values.update(overrides)
    return build_academic_isolation_fingerprint(**values)


@unittest.skipIf(
    build_academic_isolation_fingerprint is None,
    "academic isolation fingerprint is not implemented",
)
class AcademicIsolationFingerprintTests(unittest.TestCase):
    def test_length_prefix_vector_and_stable_component_order(self) -> None:
        self.assertEqual(
            canonical_length_prefixed_bytes((b"A", b"BC")),
            b"\x00\x00\x00\x00\x00\x00\x00\x01A"
            b"\x00\x00\x00\x00\x00\x00\x00\x02BC",
        )
        first = build_bundle()
        reordered = academic_rows()
        for rows in reordered.values():
            rows.reverse()
        second = build_bundle(academic_rows=reordered)

        self.assertEqual(first.schema_version, ACADEMIC_ISOLATION_SCHEMA_VERSION)
        self.assertEqual(first.parent_seed_count, 10)
        self.assertEqual(first.component_bytes, second.component_bytes)
        self.assertEqual(first.bundle_bytes, second.bundle_bytes)
        self.assertEqual(first.bundle_sha256, second.bundle_sha256)

    def test_one_row_change_changes_only_its_component_and_bundle(self) -> None:
        before = build_bundle()
        changed = academic_rows()
        changed["academic_parent_schedule_row"][0]["normalizedTitle"] = "변경된 학사일정"
        after = build_bundle(academic_rows=changed)

        self.assertNotEqual(
            before.component_sha256["academicDatabase"],
            after.component_sha256["academicDatabase"],
        )
        for component in (
            "subscription",
            "events",
            "qrs",
            "httpHeaders",
            "ics",
            "calendarRegistration",
        ):
            self.assertEqual(
                before.component_sha256[component],
                after.component_sha256[component],
            )
        self.assertNotEqual(before.bundle_sha256, after.bundle_sha256)

    def test_empty_qrs_tables_are_bound_without_inventing_live_714_873_rows(self) -> None:
        empty_qrs = {
            "academic_live_source_capture": [],
            "academic_live_source_capture_item": [],
            "academic_live_source_authority_binding": [],
            "academic_authority_source_link": [],
            "academic_authority_activation_receipt": [],
        }

        bundle = build_bundle(qrs_rows=empty_qrs)

        self.assertEqual(bundle.component_row_counts["qrs"], 0)
        self.assertEqual(
            bundle.component_sha256["qrs"],
            hashlib.sha256(bundle.component_bytes["qrs"]).hexdigest(),
        )

    def test_manifest_is_redacted_but_exact_ics_bytes_remain_bound_in_memory(self) -> None:
        bundle = build_bundle()
        manifest = bundle.manifest_json()
        self.assertEqual(bundle.ics_bytes, ICS)
        self.assertNotIn(RAW_TOKEN, manifest)
        self.assertNotIn(RAW_CAPABILITY_URL, manifest)
        self.assertNotIn("https://www.kangwon.ac.kr", manifest)
        self.assertIn(calendar_registration()["urlSha256"], manifest)
        self.assertEqual(
            current_academic_isolation_fingerprint(bundle_factory=lambda: bundle),
            bundle.bundle_sha256,
        )

    def test_wrong_parent_count_raw_token_and_raw_calendar_url_fail_closed(self) -> None:
        nine_rows = academic_rows()
        nine_rows["academic_public_seed_source"].pop()
        invalid_rows = academic_rows()
        invalid_rows["academic_parent_document"][0]["rawToken"] = RAW_TOKEN
        raw_registration = {**calendar_registration(), "url": RAW_CAPABILITY_URL}
        wrong_subscription = subscription_rows()
        wrong_subscription["subscription_feed"][0]["calendarName"] = "다른 캘린더"
        missing_qrs_board = qrs_rows()
        missing_qrs_board["academic_authority_source_link"].pop()
        short_ics = ICS.replace(
            b"BEGIN:VEVENT\r\nUID:academic-10@noticepilot\r\n"
            b"URL:https://www.kangwon.ac.kr/academic/calendar\r\nEND:VEVENT\r\n",
            b"",
        )
        leaked_capability_ics = ICS.replace(
            b"PRODID:-//NoticePilot//Academic//EN\r\n",
            b"PRODID:-//NoticePilot//Academic//EN\r\n"
            + f"URL:{RAW_POSTGRES_CAPABILITY_URL}\r\n".encode(),
        )
        for kwargs in (
            {"academic_rows": nine_rows},
            {"academic_rows": invalid_rows},
            {"calendar_registration": raw_registration},
            {"subscription_rows": wrong_subscription},
            {"qrs_rows": missing_qrs_board},
            {"ics_body": short_ics, "http_headers": {
                **headers(),
                "Content-Length": str(len(short_ics)),
            }},
            {"ics_body": leaked_capability_ics, "http_headers": {
                **headers(),
                "Content-Length": str(len(leaked_capability_ics)),
            }},
        ):
            with self.subTest(kwargs=tuple(kwargs)):
                with self.assertRaises(AcademicIsolationFingerprintError):
                    build_bundle(**kwargs)

    def test_private_evidence_loader_rejects_symlink_mode_and_noncanonical_base64(self) -> None:
        payload = {
            "schemaVersion": "noticepilot.academicIsolationEvidence.v0.1",
            "httpHeaders": headers(),
            "icsBodyBase64": base64.b64encode(ICS).decode("ascii"),
            "calendarRegistration": calendar_registration(),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o700)
            path = root / "academic-evidence.json"
            path.write_text(
                json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n",
                encoding="utf-8",
            )
            path.chmod(0o600)
            loaded = load_private_academic_isolation_evidence(path)
            self.assertEqual(loaded["icsBody"], ICS)

            payload["icsBodyBase64"] = payload["icsBodyBase64"].rstrip("=")
            path.write_text(json.dumps(payload), encoding="utf-8")
            path.chmod(0o600)
            with self.assertRaises(AcademicIsolationFingerprintError):
                load_private_academic_isolation_evidence(path)

            path.unlink()
            target = root / "target.json"
            target.write_text("{}", encoding="utf-8")
            target.chmod(0o600)
            path.symlink_to(target)
            with self.assertRaises(AcademicIsolationFingerprintError):
                load_private_academic_isolation_evidence(path)


class AcademicIsolationFingerprintRedTest(unittest.TestCase):
    def test_module_exists(self) -> None:
        self.assertIsNotNone(
            build_academic_isolation_fingerprint,
            "published_notice_academic_isolation_fingerprint.py is missing",
        )

    def test_private_evidence_writer_creates_one_canonical_mode_0600_file(self) -> None:
        self.assertIsNotNone(
            write_private_academic_isolation_evidence,
            "private academic evidence writer is missing",
        )
        payload = academic_evidence_payload()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o700)
            path = root / "academic-isolation-evidence.json"

            receipt = write_private_academic_isolation_evidence(path, payload)

            expected = (
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            ).encode("utf-8")
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(receipt["contentSha256"], hashlib.sha256(expected).hexdigest())
            self.assertNotIn(RAW_TOKEN, json.dumps(receipt))
            self.assertNotIn(RAW_CAPABILITY_URL, json.dumps(receipt))
            self.assertEqual(
                load_private_academic_isolation_evidence(path)["icsBody"],
                ICS,
            )

            with self.assertRaises(AcademicIsolationFingerprintError):
                write_private_academic_isolation_evidence(path, payload)

    def test_private_evidence_writer_rejects_noncanonical_or_unsafe_target(self) -> None:
        self.assertIsNotNone(
            write_private_academic_isolation_evidence,
            "private academic evidence writer is missing",
        )
        payload = academic_evidence_payload()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o700)
            target = root / "target.json"
            target.write_text("{}\n", encoding="utf-8")
            target.chmod(0o600)
            symlink = root / "academic-isolation-evidence.json"
            symlink.symlink_to(target)
            with self.assertRaises(AcademicIsolationFingerprintError):
                write_private_academic_isolation_evidence(symlink, payload)

            invalid = copy.deepcopy(payload)
            invalid["calendarRegistration"]["url"] = RAW_CAPABILITY_URL
            with self.assertRaises(AcademicIsolationFingerprintError):
                write_private_academic_isolation_evidence(
                    root / "invalid-evidence.json",
                    invalid,
                )


if __name__ == "__main__":
    unittest.main()
