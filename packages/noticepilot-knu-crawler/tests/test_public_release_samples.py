"""Offline checks for the demonstration data shipped with the public package."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CRAWLER_ROOT = Path(__file__).resolve().parents[1]


class PublicReleaseSamplesTest(unittest.TestCase):
    def run_check(self, filename, flag, *args):
        result = subprocess.run(
            [sys.executable, "-B", filename, flag, *args],
            cwd=CRAWLER_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"Bundled fixture check failed for {filename} (exit {result.returncode})",
        )
        return result.stdout

    def test_offline_candidate_check_reads_the_bundled_notices(self):
        output = self.run_check(
            "noticepilot_candidate_extractor.py", "--offline-candidate-check"
        )
        self.assertIn("knu-720-900001", output)
        self.assertIn("knu-721-900002", output)

    def test_offline_ics_check_exports_the_bundled_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            output = self.run_check(
                "noticepilot_ics_exporter.py", "--offline-export-check",
                "--output-dir", directory,
            )
            report = json.loads(output)["offlineIcsExportCheck"]
            ics = (Path(directory) / "noticepilot.ics").read_bytes()
            self.assertEqual(report["eventCount"], 2)
            self.assertEqual(ics.count(b"BEGIN:VEVENT\r\n"), 2)
            self.assertIn(b"DTSTART;TZID=Asia/Seoul:20261222T170000", ics)

    def test_foundation_builds_from_synthetic_notices_without_a_prebuilt_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            foundation = Path(directory) / "foundation"
            output = self.run_check(
                "tools/build_synthetic_foundation.py", "--output-dir", str(foundation)
            )
            report = json.loads(output)
            self.assertEqual(report["notices"], 3)
            self.assertEqual(report["studentEvents"], 2)
            self.assertEqual(report["jobEvents"], 1)

            sys.path.insert(0, str(CRAWLER_ROOT))
            try:
                from noticepilot_postgres_persistence import build_foundation_bootstrap_bundle
                bundle = build_foundation_bootstrap_bundle(foundation)
            finally:
                sys.path.pop(0)
            self.assertEqual(bundle.counts["source_notice"], 3)
            self.assertEqual(bundle.counts["calendar_event"], 3)
            self.assertEqual(bundle.counts["feed_snapshot"], 2)
