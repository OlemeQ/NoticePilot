"""Strict adapter for the existing KNU crawler v0.4.4 output contract."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Mapping


class ExistingCrawlerAcademicAdapterError(ValueError):
    """The existing crawler output cannot safely be published."""


@dataclass(frozen=True)
class ExistingCrawlerAcademicInput:
    source_notice_id: str
    source_post_id: str
    title: str
    source_url: str | None
    published_at: str | None
    observed_at: str
    content_hash: str
    academic_scope_id: str
    subscription_bundle: str
    event_projection: dict[str, object]
    source_payload: dict[str, object]
    projection_digest: str


def _require_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ExistingCrawlerAcademicAdapterError(f"invalid {label}")
    return value


def _projection_digest(value: Mapping[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def adapt_existing_crawler_output(
    normalized_notice: Mapping[str, object],
    candidate_or_event: Mapping[str, object],
    *,
    academic_scope_id: str,
    subscription_bundle: str,
) -> ExistingCrawlerAcademicInput:
    if not isinstance(normalized_notice, Mapping) or normalized_notice.get("schemaVersion") != "noticepilot.normalizedNotice.v0.4":
        raise ExistingCrawlerAcademicAdapterError("unknown normalized notice schema")
    if not isinstance(candidate_or_event, Mapping):
        raise ExistingCrawlerAcademicAdapterError("invalid candidate")
    notice_id = _require_string(normalized_notice.get("noticeId"), "notice identity")
    candidate_id = _require_string(candidate_or_event.get("sourceNoticeId"), "candidate source identity")
    if candidate_id != notice_id:
        raise ExistingCrawlerAcademicAdapterError("conflicting source identity")
    if candidate_or_event.get("status") == "needs_review" or candidate_or_event.get("includeInCalendarFeed") is not True:
        raise ExistingCrawlerAcademicAdapterError("candidate is not publishable")
    start = candidate_or_event.get("normalizedStart")
    if not isinstance(start, str) or not start:
        raise ExistingCrawlerAcademicAdapterError("missing authoritative date")
    if academic_scope_id != "chuncheon_samcheok" or subscription_bundle not in {"spring_summer", "fall_winter", "both"}:
        raise ExistingCrawlerAcademicAdapterError("unsupported academic preference")
    crawler = normalized_notice.get("crawler")
    if not isinstance(crawler, Mapping):
        raise ExistingCrawlerAcademicAdapterError("missing crawler observation")
    projection = {
        key: candidate_or_event[key]
        for key in ("id", "title", "normalizedStart", "normalizedEnd", "isAllDay", "eventType", "targetActor", "sourceUrl")
        if key in candidate_or_event
    }
    return ExistingCrawlerAcademicInput(
        source_notice_id=notice_id,
        source_post_id=_require_string(normalized_notice.get("pstSn"), "source post ID"),
        title=_require_string(normalized_notice.get("title"), "title"),
        source_url=normalized_notice.get("sourceUrl") if isinstance(normalized_notice.get("sourceUrl"), str) else None,
        published_at=normalized_notice.get("publishedAt") if isinstance(normalized_notice.get("publishedAt"), str) else None,
        observed_at=_require_string(crawler.get("crawledAt"), "observation timestamp"),
        content_hash=_require_string(normalized_notice.get("contentHash"), "content hash"),
        academic_scope_id=academic_scope_id,
        subscription_bundle=subscription_bundle,
        event_projection=projection,
        source_payload=dict(normalized_notice),
        projection_digest=_projection_digest(projection),
    )
