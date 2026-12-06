"""Thin runtime orchestration for private academic-calendar board observations."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from noticepilot_academic_authority_activation_adapter import (
    AcademicAuthorityActivationAdapter,
)
from noticepilot_academic_live_source_adapters import (
    PARSER_VERSION,
    PARENT_2026_DOCUMENT_SHA256,
    AcademicYearCohortAuthority,
    parse_academic_schedule_source_batch,
)
from noticepilot_academic_live_source_capture_adapter import (
    capture_request_from_parser_records,
)
from noticepilot_academic_parent_matching import match_academic_capture_item
from noticepilot_academic_parent_schedule import load_academic_parent_schedule
from noticepilot_academic_term_bundle_policy import load_academic_term_bundle_policy
from noticepilot_postgres_direct_feed import render_direct_feed, resolve_direct_feed
from noticepilot_postgres_persistence import canonical_sha256
from persistence.academic_parent_authority_store import AcademicAuthorityBindingRequest
from persistence.postgres_academic_live_source_store import PostgresAcademicLiveSourceStore
from persistence.postgres_academic_parent_authority_store import (
    PostgresAcademicParentAuthorityStore,
)


_MATCHING_POLICY_VERSION = "noticepilot.academicParentMatching.v0.1"
_TERM_POLICY_VERSION = "noticepilot.academicTermBundlePolicy.v0.1"
_UNCHANGED_ACTIVATION_STATUSES = frozenset({"reused", "already_applied"})


class AcademicScheduleOperatorRuntimeError(RuntimeError):
    """Raised when the operator cannot produce a valid private observation."""


@dataclass(frozen=True)
class AcademicBoardProcessResult:
    board_id: str
    status: str
    capture_status: str
    fetched: int
    normalized: int
    unchanged: int
    bound: int
    activated: int
    review_only: int
    skipped: int
    activation_statuses: tuple[str, ...]


@dataclass(frozen=True)
class AcademicFeedRenderSnapshot:
    feed_id: str
    profile_id: str
    token_fingerprint: str
    event_count: int
    ics_sha256: str


class AcademicScheduleBoardProcessor:
    """Coordinates existing capture, matching, binding, and activation contracts."""

    def __init__(
        self,
        *,
        live_store: object,
        parent_store: object,
        activation_adapter: object,
        parent_schedule: Mapping[str, object],
        term_policy: Mapping[str, object],
    ) -> None:
        self.live_store = live_store
        self.parent_store = parent_store
        self.activation_adapter = activation_adapter
        self.parent_schedule = parent_schedule
        self.term_policy = term_policy

    @classmethod
    def from_database_url(
        cls,
        database_url: str,
        *,
        foundation_root: Path | None = None,
    ) -> "AcademicScheduleBoardProcessor":
        root = foundation_root or Path(__file__).resolve().parent
        parent_schedule = load_academic_parent_schedule(
            root / "configs/academic_parent_schedules/knu_2026_academic_calendar.v0.1.json"
        )
        term_policy = load_academic_term_bundle_policy(
            root / "configs/academic_term_bundle_policy.v0.1.json"
        )
        live_store = PostgresAcademicLiveSourceStore(database_url=database_url)
        parent_store = PostgresAcademicParentAuthorityStore(database_url=database_url)
        seeded = parent_store.seed_parent_authority(parent_schedule)
        if seeded.status not in {"committed", "already_applied"}:
            raise AcademicScheduleOperatorRuntimeError(
                "academic parent authority seed did not commit"
            )
        return cls(
            live_store=live_store,
            parent_store=parent_store,
            activation_adapter=AcademicAuthorityActivationAdapter.from_database_url(
                database_url
            ),
            parent_schedule=parent_schedule,
            term_policy=term_policy,
        )

    def process_board(
        self,
        *,
        board_id: str,
        year: int,
        requested_url: str,
        body_bytes: bytes,
        content_type: str,
        fetched_at: str,
    ) -> AcademicBoardProcessResult:
        if not isinstance(body_bytes, bytes):
            raise AcademicScheduleOperatorRuntimeError("academic schedule source body is invalid")
        try:
            source_html = body_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AcademicScheduleOperatorRuntimeError(
                "academic schedule source body is not UTF-8"
            ) from exc

        batch = parse_academic_schedule_source_batch(
            source_html,
            board=board_id,
            search_year=year,
            parent_authority=AcademicYearCohortAuthority(
                academic_year=year,
                parent_document_sha256=PARENT_2026_DOCUMENT_SHA256,
            ),
            observed_at=fetched_at,
        )
        if not batch.records:
            raise AcademicScheduleOperatorRuntimeError(
                "academic schedule source produced no valid rows"
            )

        body_sha256 = hashlib.sha256(body_bytes).hexdigest()
        capture_id = "academic-" + canonical_sha256({
            "boardId": board_id,
            "year": year,
            "fetchedAt": fetched_at,
            "bodySha256": body_sha256,
        })[:32]
        request = capture_request_from_parser_records(
            capture_id=capture_id,
            board_id=board_id,
            requested_url=requested_url,
            effective_url=requested_url,
            fetched_at=fetched_at,
            http_status=200,
            content_type=content_type,
            etag=None,
            last_modified=None,
            body_bytes=body_bytes,
            parser_name="noticepilot.academicScheduleSource",
            parser_version=PARSER_VERSION,
            records=batch.records,
        )
        capture = self.live_store.persist(request)

        bound = 0
        activated = 0
        review_only = 0
        unchanged = 0
        activation_statuses: list[str] = []
        for item in self.parent_store.read_capture_items(capture.capture_row_id):
            resolution = match_academic_capture_item(
                capture_item=item.to_matching_input(),
                parent_schedule=self.parent_schedule,
                term_bundle_policy=self.term_policy,
            )
            binding = self.parent_store.persist_binding(AcademicAuthorityBindingRequest(
                resolution=resolution,
                matching_policy_version=_MATCHING_POLICY_VERSION,
                term_policy_version=_TERM_POLICY_VERSION,
                parent_document_id=str(
                    self.parent_schedule["parentDocument"]["parentDocumentId"]
                ),
            ))
            bound += 1
            if not resolution.auto_activation_eligible:
                review_only += 1
                continue
            activation = self.activation_adapter.activate(binding.binding_id)
            activated += 1
            activation_statuses.append(activation.status)
            if activation.status in _UNCHANGED_ACTIVATION_STATUSES:
                unchanged += 1

        return AcademicBoardProcessResult(
            board_id=board_id,
            status="processed",
            capture_status=capture.status,
            fetched=1,
            normalized=len(batch.records),
            unchanged=unchanged,
            bound=bound,
            activated=activated,
            review_only=review_only,
            skipped=len(batch.failures),
            activation_statuses=tuple(activation_statuses),
        )


def count_active_academic_feeds(*, database_url: str) -> int:
    """Count active QRS direct feeds through a read-only database transaction."""
    connection = None
    try:
        import psycopg  # type: ignore

        connection = psycopg.connect(
            database_url,
            connect_timeout=5,
            application_name="noticepilot_academic_operator_feed_inspection_v01",
        )
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '10s'")
            cursor.execute("SET LOCAL lock_timeout = '3s'")
            cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
            cursor.execute(
                """
                SELECT count(*)
                FROM noticepilot.subscription_feed AS feed
                JOIN noticepilot.academic_direct_feed_registration AS registration
                  ON registration.feed_id = feed.feed_id
                 AND registration.profile_id = feed.profile_id
                JOIN noticepilot.subscription_profile_head AS head
                  ON head.profile_id = feed.profile_id
                WHERE feed.status = 'active'
                  AND head.status = 'active'
                """
            )
            row = cursor.fetchone()
        if (
            row is None
            or isinstance(row[0], bool)
            or not isinstance(row[0], int)
            or row[0] < 0
        ):
            raise AcademicScheduleOperatorRuntimeError(
                "academic direct-feed count is invalid"
            )
        return row[0]
    except AcademicScheduleOperatorRuntimeError:
        raise
    except Exception as exc:
        raise AcademicScheduleOperatorRuntimeError(
            "academic direct-feed inspection failed"
        ) from exc
    finally:
        if connection is not None:
            connection.close()


def render_academic_feed_snapshot(
    *, database_url: str, token: str,
) -> AcademicFeedRenderSnapshot | None:
    """Return non-secret metadata for an existing rendered direct feed."""
    resolved = resolve_direct_feed(database_url=database_url, token=token)
    if resolved is None:
        return None
    rendered = render_direct_feed(database_url=database_url, token=token)
    if rendered is None:
        return None
    return AcademicFeedRenderSnapshot(
        feed_id=resolved.feed_id,
        profile_id=str(resolved.profile["profileId"]),
        token_fingerprint=hashlib.sha256(token.encode("utf-8")).hexdigest()[:12],
        event_count=rendered.event_count,
        ics_sha256=hashlib.sha256(rendered.body).hexdigest(),
    )


__all__ = [
    "AcademicBoardProcessResult",
    "AcademicFeedRenderSnapshot",
    "AcademicScheduleBoardProcessor",
    "AcademicScheduleOperatorRuntimeError",
    "count_active_academic_feeds",
    "render_academic_feed_snapshot",
]
