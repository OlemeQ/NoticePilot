from __future__ import annotations

import json
from pathlib import Path
import unittest

from noticepilot_existing_crawler_academic_adapter import (
    ExistingCrawlerAcademicAdapterError,
    adapt_existing_crawler_output,
)


ROOT = Path(__file__).resolve().parents[3]


def fixture(name: str) -> dict[str, object]:
    return json.loads((ROOT / "test-corpus" / "fixtures" / name).read_text(encoding="utf-8"))


class ExistingCrawlerAcademicAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.notice = fixture("knu-crawler-v0.4.4/normalized-notice-720.sample.json")
        self.candidates = fixture("knu-rule-candidates-v0.4/knu-720-900001.candidates.sample.json")

    def test_adapts_existing_publishable_candidate_without_changing_identity_or_observation(self) -> None:
        value = adapt_existing_crawler_output(
            self.notice,
            self.candidates["candidates"][0],
            academic_scope_id="chuncheon_samcheok",
            subscription_bundle="spring_summer",
        )
        self.assertEqual(value.source_notice_id, "knu-720-900001")
        self.assertEqual(value.source_post_id, "900001")
        self.assertEqual(value.content_hash, self.notice["contentHash"])
        self.assertEqual(value.observed_at, self.notice["crawler"]["crawledAt"])
        self.assertEqual(value.event_projection["normalizedStart"], "2026-08-03T18:00:00+09:00")

    def test_adapter_digest_is_deterministic(self) -> None:
        first = adapt_existing_crawler_output(self.notice, self.candidates["candidates"][0], academic_scope_id="chuncheon_samcheok", subscription_bundle="spring_summer")
        second = adapt_existing_crawler_output(self.notice, self.candidates["candidates"][0], academic_scope_id="chuncheon_samcheok", subscription_bundle="spring_summer")
        self.assertEqual(first.projection_digest, second.projection_digest)

    def test_rejects_needs_review_candidate(self) -> None:
        with self.assertRaises(ExistingCrawlerAcademicAdapterError):
            adapt_existing_crawler_output(self.notice, self.candidates["candidates"][1], academic_scope_id="chuncheon_samcheok", subscription_bundle="spring_summer")

    def test_rejects_conflicting_source_identity(self) -> None:
        candidate = dict(self.candidates["candidates"][0])
        candidate["sourceNoticeId"] = "knu-714-conflict"
        with self.assertRaises(ExistingCrawlerAcademicAdapterError):
            adapt_existing_crawler_output(self.notice, candidate, academic_scope_id="chuncheon_samcheok", subscription_bundle="spring_summer")

    def test_rejects_missing_authoritative_date(self) -> None:
        candidate = dict(self.candidates["candidates"][0])
        candidate["normalizedStart"] = None
        with self.assertRaises(ExistingCrawlerAcademicAdapterError):
            adapt_existing_crawler_output(self.notice, candidate, academic_scope_id="chuncheon_samcheok", subscription_bundle="spring_summer")

