"""Idempotent persistence for existing crawler academic output."""
from __future__ import annotations

import secrets
import json
import re
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from noticepilot_existing_crawler_academic_adapter import ExistingCrawlerAcademicInput
from persistence.academic_companion_store import AcademicActivationRequest
from persistence.postgres_academic_companion_store import PostgresAcademicCompanionStore


@dataclass(frozen=True)
class PersistResult:
    calendar_event_id: str
    active_revision_id: str
    head_generation: int


@dataclass(frozen=True)
class SeedBatchPersistResult:
    results: tuple[PersistResult, ...]
    seeded_count: int
    already_applied_count: int


@dataclass(frozen=True)
class _PublicAcademicSeedPrecheck:
    persisted_result: PersistResult | None
    event_id: str | None


class DirectFeedPersistenceError(RuntimeError):
    pass


class DirectFeedIntegrityError(RuntimeError):
    pass


class DirectFeedUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProvisionedDirectFeed:
    profile_id: str
    profile_revision: int
    feed_id: str
    subscription_path: str
    token_fingerprint: str
    subscribed_at: str
    status: str


@dataclass(frozen=True)
class ResolvedDirectFeed:
    profile: dict[str, object]
    academic_scope_ids: tuple[str, ...]
    subscription_bundles: tuple[str, ...]
    subscribed_at: str
    feed_id: str
    calendar_name: str
    status: str


@dataclass(frozen=True)
class RenderedDirectFeed:
    body: bytes
    event_count: int


_PUBLIC_ACADEMIC_SEED_PREFIX = "acadparentsrc_"
_PUBLIC_ACADEMIC_SEED_ID_RE = re.compile(r"acadparentsrc_[0-9a-f]{32}")
_PUBLIC_ACADEMIC_SEED_LOCK = (
    "noticepilot:public-academic-beta-seed-identity:v0.1"
)
_PUBLIC_ACADEMIC_SEED_WRITE = ContextVar(
    "noticepilot_public_academic_seed_write",
    default=False,
)


def _opaque(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(16)}"


def _connect(database_url: str) -> Any:
    import psycopg
    return psycopg.connect(database_url, connect_timeout=5)


def _source_category(value: ExistingCrawlerAcademicInput) -> str:
    board = value.source_payload.get("board")
    if (
        value.source_payload.get("schemaVersion")
        == "noticepilot.publicAcademicBetaSeedRecord.v0.1"
    ):
        return "official_academic_calendar"
    return (
        board.get("category")
        if isinstance(board, dict) and isinstance(board.get("category"), str)
        else "school_notice"
    )


def _source_identity(value: ExistingCrawlerAcademicInput) -> str:
    category = _source_category(value)
    return f"kangwon.ac.kr:{category}:{value.source_post_id}"


def _upsert_source(value: ExistingCrawlerAcademicInput, database_url: str) -> None:
    from psycopg.types.json import Jsonb
    category = _source_category(value)
    connection = _connect(database_url)
    try:
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute("SELECT content_hash FROM noticepilot.source_notice WHERE source_notice_id = %s FOR UPDATE", (value.source_notice_id,))
            existing = cursor.fetchone()
            if existing is None:
                cursor.execute("""INSERT INTO noticepilot.source_notice
                  (source_notice_id,institution_id,canonical_board_category,source_post_id,source_identity_key,title,source_url,canonical_source_url,published_at,fetched_at,content_hash,status,source_revision,payload,created_at,updated_at)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',1,%s,%s,%s)""",
                  (value.source_notice_id, "kangwon.ac.kr", category, value.source_post_id, _source_identity(value), value.title, value.source_url, value.source_url, value.published_at, value.observed_at, value.content_hash, Jsonb(value.source_payload), value.observed_at, value.observed_at))
            else:
                changed = str(existing[0]) != value.content_hash
                cursor.execute("""UPDATE noticepilot.source_notice
                  SET title=%s, source_url=%s, canonical_source_url=%s, published_at=%s, fetched_at=%s,
                      content_hash=%s, payload=%s, updated_at=%s,
                      source_revision=source_revision + CASE WHEN %s THEN 1 ELSE 0 END
                  WHERE source_notice_id=%s""",
                  (value.title, value.source_url, value.source_url, value.published_at, value.observed_at, value.content_hash, Jsonb(value.source_payload), value.observed_at, changed, value.source_notice_id))
    finally:
        connection.close()


def _existing_event_for_source(value: ExistingCrawlerAcademicInput, database_url: str) -> str | None:
    connection = _connect(database_url)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT calendar_event_id FROM noticepilot.academic_source_event_binding WHERE source_notice_id=%s", (value.source_notice_id,))
            row = cursor.fetchone()
            if row:
                return str(row[0])
            cursor.execute("""SELECT calendar_event_id FROM noticepilot.academic_calendar_event_activation
                WHERE event_payload->>'canonicalSourceNoticeId' = %s ORDER BY head_generation DESC LIMIT 1""", (value.source_notice_id,))
            row = cursor.fetchone()
            return str(row[0]) if row else None
    finally:
        connection.close()


def _payloads(value: ExistingCrawlerAcademicInput, event_id: str, previous: dict[str, object] | None) -> tuple[dict[str, object], dict[str, object], dict[str, object], str | None, int | None]:
    revision_id = _opaque("evrev")
    generation = 1 if previous is None else int(previous["headGeneration"]) + 1
    revision_number = generation
    candidate_id = str(value.event_projection.get("id", value.source_notice_id))
    event = {"schemaVersion":"noticepilot.calendarEventRegistryEvent.v0.1","calendarEventId":event_id,"idStrategy":"registry_assigned_opaque_v0","registryId":"existing-crawler-direct-feed-v0.1","canonicalCandidateId":candidate_id,"canonicalSourceNoticeId":value.source_notice_id,"sourceCandidateIds":[candidate_id],"sourceNoticeIds":[value.source_notice_id],"relationBasis":"singleton","projection":value.event_projection,"status":"published","revisionNumber":revision_number,"sequence":revision_number-1,"activeRevisionId":revision_id,"version":revision_number,"createdAt":value.observed_at,"updatedAt":value.observed_at,"icsUidMigrationPerformed":False}
    revision = {"schemaVersion":"noticepilot.calendarEventRevision.v0.1","revisionId":revision_id,"calendarEventId":event_id,"revisionNumber":revision_number,"sequence":revision_number-1,"kind":"created" if previous is None else "extension","sourceCandidateId":candidate_id,"previousRevisionId":None if previous is None else previous["activeRevisionId"],"projection":value.event_projection,"active":True,"recordedAt":value.observed_at,"evidencePairIds":[]}
    authority = {"schemaVersion":"noticepilot.academicCalendarRevisionAuthority.v0.1","calendarEventId":event_id,"calendarEventRevisionId":revision_id,"reconciliationDomain":"official_academic_calendar","academicCalendarScopeId":value.academic_scope_id,"reviewState":"auto_confirmed","hasValidNormalizedDate":True,"hasAuthoritativeOperationalDate":True,"representativeSourceLinkId":_opaque("evsrc"),"representativeSourcePublicationStatus":"published_official_url"}
    return event, revision, authority, None if previous is None else str(previous["activeRevisionId"]), None if previous is None else int(previous["headGeneration"])


def _upsert_binding(value: ExistingCrawlerAcademicInput, event_id: str, database_url: str) -> None:
    connection = _connect(database_url)
    try:
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute("""INSERT INTO noticepilot.academic_source_event_binding
              (source_notice_id,calendar_event_id,academic_scope_id,subscription_bundle,projection_digest,created_at,updated_at)
              VALUES (%s,%s,%s,%s,%s,%s,%s)
              ON CONFLICT (source_notice_id) DO UPDATE SET projection_digest=EXCLUDED.projection_digest, updated_at=EXCLUDED.updated_at""",
              (value.source_notice_id,event_id,value.academic_scope_id,value.subscription_bundle,value.projection_digest,value.observed_at,value.observed_at))
    finally:
        connection.close()


def persist_existing_crawler_academic_input(
    value: ExistingCrawlerAcademicInput,
    *,
    database_url: str,
    failure_point: str | None = None,
    _seed_precheck: _PublicAcademicSeedPrecheck | None = None,
) -> PersistResult:
    """Persist in independently retryable source, activation, then binding stages."""
    if (
        value.source_notice_id.startswith(_PUBLIC_ACADEMIC_SEED_PREFIX)
        and not _PUBLIC_ACADEMIC_SEED_WRITE.get()
    ):
        raise DirectFeedPersistenceError("reserved public academic seed identity")
    if _seed_precheck is not None and (
        not value.source_notice_id.startswith(_PUBLIC_ACADEMIC_SEED_PREFIX)
        or not _PUBLIC_ACADEMIC_SEED_WRITE.get()
        or _seed_precheck.persisted_result is not None
    ):
        raise DirectFeedPersistenceError("seed_identity_conflict")
    _upsert_source(value, database_url)
    if failure_point == "after_source_upsert":
        raise DirectFeedPersistenceError("injected source-stage failure")
    if _seed_precheck is None:
        event_id = _existing_event_for_source(value, database_url) or _opaque("evt")
    else:
        event_id = _seed_precheck.event_id or _opaque("evt")
    store = PostgresAcademicCompanionStore(database_url=database_url)
    existing_context = None
    try:
        existing_context = store.load_active_context(event_id)
    except Exception:
        pass
    existing_digest = None
    if existing_context is not None:
        connection = _connect(database_url)
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT projection_digest FROM noticepilot.academic_source_event_binding WHERE source_notice_id=%s", (value.source_notice_id,))
                row = cursor.fetchone()
                existing_digest = str(row[0]) if row else None
        finally:
            connection.close()
        if (
            existing_digest is None
            and value.source_notice_id.startswith(_PUBLIC_ACADEMIC_SEED_PREFIX)
        ):
            revisions = existing_context.get("revisions")
            if (
                isinstance(revisions, list)
                and len(revisions) == 1
                and isinstance(revisions[0], Mapping)
                and isinstance(revisions[0].get("projection"), Mapping)
            ):
                from noticepilot_postgres_persistence import canonical_sha256

                existing_digest = canonical_sha256(revisions[0]["projection"])
    if existing_context is None or existing_digest != value.projection_digest:
        previous = None if existing_context is None else {"activeRevisionId": existing_context["calendarEvent"]["activeRevisionId"], "headGeneration": existing_context["headGeneration"]}
        event, revision, authority, expected_revision, expected_generation = _payloads(value, event_id, previous)
        result = store.activate(AcademicActivationRequest(event, revision, authority, expected_revision, expected_generation))
    else:
        result = type("Result", (), {"calendar_event_id":event_id,"active_revision_id":existing_context["calendarEvent"]["activeRevisionId"],"head_generation":existing_context["headGeneration"]})()
    if failure_point == "after_activation":
        raise DirectFeedPersistenceError("injected activation-stage failure")
    _upsert_binding(value, result.calendar_event_id, database_url)
    return PersistResult(result.calendar_event_id, result.active_revision_id, int(result.head_generation))


def _existing_public_academic_seed(
    cursor: Any,
    value: ExistingCrawlerAcademicInput,
) -> _PublicAcademicSeedPrecheck:
    from noticepilot_postgres_persistence import canonical_sha256

    cursor.execute(
        """SELECT s.content_hash,s.payload,s.canonical_source_url,s.source_post_id,
                  b.calendar_event_id,
                  b.projection_digest,
                  h.active_revision_id,
                  h.head_generation,
                  a.revision_payload
           FROM noticepilot.source_notice s
           LEFT JOIN noticepilot.academic_source_event_binding b
             ON b.source_notice_id=s.source_notice_id
           LEFT JOIN noticepilot.academic_calendar_event_head h
             ON h.calendar_event_id=b.calendar_event_id
           LEFT JOIN noticepilot.academic_calendar_event_activation a
             ON a.calendar_event_id=h.calendar_event_id
            AND a.revision_id=h.active_revision_id
           WHERE s.source_notice_id=%s""",
        (value.source_notice_id,),
    )
    row = cursor.fetchone()
    cursor.execute(
        """SELECT oa.calendar_event_id,
                  oh.active_revision_id,
                  oh.head_generation,
                  oa.revision_payload,
                  ob.source_notice_id
           FROM noticepilot.academic_calendar_event_activation oa
           JOIN noticepilot.academic_calendar_event_head oh
             ON oh.calendar_event_id=oa.calendar_event_id
            AND oh.active_revision_id=oa.revision_id
            AND oh.head_generation=oa.head_generation
           LEFT JOIN noticepilot.academic_source_event_binding ob
             ON ob.calendar_event_id=oa.calendar_event_id
           WHERE oa.event_payload->>'canonicalSourceNoticeId'=%s
           ORDER BY oa.calendar_event_id""",
        (value.source_notice_id,),
    )
    candidates = cursor.fetchall()
    if len(candidates) > 1:
        raise DirectFeedPersistenceError("seed_identity_conflict")

    candidate = candidates[0] if candidates else None
    if candidate is not None:
        (
            candidate_event_id,
            candidate_revision_id,
            candidate_generation,
            candidate_revision_payload,
            candidate_binding_source_id,
        ) = candidate
        if (
            not isinstance(candidate_event_id, str)
            or not isinstance(candidate_revision_id, str)
            or not isinstance(candidate_generation, int)
            or isinstance(candidate_generation, bool)
            or not isinstance(candidate_revision_payload, Mapping)
            or (
                candidate_binding_source_id is not None
                and candidate_binding_source_id != value.source_notice_id
            )
        ):
            raise DirectFeedPersistenceError("seed_identity_conflict")
        candidate_projection = candidate_revision_payload.get("projection")
        if (
            not isinstance(candidate_projection, Mapping)
            or canonical_sha256(candidate_projection) != value.projection_digest
        ):
            raise DirectFeedPersistenceError("seed_identity_conflict")
    else:
        candidate_event_id = None
        candidate_revision_id = None
        candidate_generation = None
        candidate_revision_payload = None
        candidate_binding_source_id = None

    if row is None:
        if candidate_binding_source_id is not None:
            raise DirectFeedPersistenceError("seed_identity_conflict")
        return _PublicAcademicSeedPrecheck(None, candidate_event_id)

    (
        content_hash,
        source_payload,
        canonical_source_url,
        source_post_id,
        bound_event_id,
        projection_digest,
        bound_revision_id,
        bound_generation,
        bound_revision_payload,
    ) = row
    revision_projection = (
        bound_revision_payload.get("projection")
        if isinstance(bound_revision_payload, Mapping)
        else None
    )
    if (
        str(content_hash) != value.content_hash
        or not isinstance(source_payload, Mapping)
        or canonical_sha256(source_payload) != canonical_sha256(value.source_payload)
        or canonical_source_url != value.source_url
        or str(source_post_id) != value.source_post_id
    ):
        raise DirectFeedPersistenceError("seed_identity_conflict")
    if bound_event_id is not None:
        if (
            not isinstance(bound_event_id, str)
            or (
                candidate_event_id is not None
                and candidate_event_id != bound_event_id
            )
            or (
                candidate_event_id is None
                and (
                    bound_revision_id is not None
                    or bound_generation is not None
                    or bound_revision_payload is not None
                )
            )
        ):
            raise DirectFeedPersistenceError("seed_identity_conflict")
        event_id = bound_event_id
        active_revision_id = bound_revision_id
        head_generation = bound_generation
    else:
        if candidate_binding_source_id is not None:
            raise DirectFeedPersistenceError("seed_identity_conflict")
        event_id = candidate_event_id
        active_revision_id = candidate_revision_id
        head_generation = candidate_generation
        revision_projection = (
            candidate_revision_payload.get("projection")
            if isinstance(candidate_revision_payload, Mapping)
            else None
        )
    if (
        projection_digest is not None
        and str(projection_digest) != value.projection_digest
    ) or (
        revision_projection is not None
        and (
            not isinstance(revision_projection, Mapping)
            or canonical_sha256(revision_projection) != value.projection_digest
        )
    ):
        raise DirectFeedPersistenceError("seed_identity_conflict")
    complete = (
        str(projection_digest) == value.projection_digest
        and isinstance(revision_projection, Mapping)
        and canonical_sha256(revision_projection) == value.projection_digest
        and isinstance(event_id, str)
        and isinstance(active_revision_id, str)
        and isinstance(head_generation, int)
        and not isinstance(head_generation, bool)
    )
    if not complete:
        return _PublicAcademicSeedPrecheck(None, event_id)
    return _PublicAcademicSeedPrecheck(
        PersistResult(event_id, active_revision_id, head_generation),
        event_id,
    )


def persist_public_academic_beta_seed_inputs(
    values: Sequence[ExistingCrawlerAcademicInput],
    *,
    database_url: str,
    connection_factory: Callable[[], object] | None = None,
) -> SeedBatchPersistResult:
    """Precheck and persist the reserved seed domain under one session lock."""
    seed_values = tuple(values)
    if (
        not seed_values
        or any(
            not isinstance(value, ExistingCrawlerAcademicInput)
            or not _PUBLIC_ACADEMIC_SEED_ID_RE.fullmatch(value.source_notice_id)
            for value in seed_values
        )
        or len({value.source_notice_id for value in seed_values}) != len(seed_values)
    ):
        raise DirectFeedPersistenceError("seed_identity_conflict")

    connection = connection_factory() if connection_factory else _connect(database_url)
    cursor = None
    locked = False
    try:
        cursor = connection.cursor()
        cursor.execute(
            "SELECT pg_advisory_lock(hashtextextended(%s, 0))",
            (_PUBLIC_ACADEMIC_SEED_LOCK,),
        )
        locked = True
        existing: dict[str, PersistResult] = {}
        missing: list[
            tuple[ExistingCrawlerAcademicInput, _PublicAcademicSeedPrecheck]
        ] = []
        for value in seed_values:
            precheck = _existing_public_academic_seed(cursor, value)
            if precheck.persisted_result is None:
                missing.append((value, precheck))
            else:
                existing[value.source_notice_id] = precheck.persisted_result

        persisted: dict[str, PersistResult] = {}
        context_token = _PUBLIC_ACADEMIC_SEED_WRITE.set(True)
        try:
            for value, precheck in missing:
                persisted[value.source_notice_id] = (
                    persist_existing_crawler_academic_input(
                        value,
                        database_url=database_url,
                        _seed_precheck=precheck,
                    )
                )
        finally:
            _PUBLIC_ACADEMIC_SEED_WRITE.reset(context_token)

        results = tuple(
            existing.get(value.source_notice_id)
            or persisted[value.source_notice_id]
            for value in seed_values
        )
        return SeedBatchPersistResult(
            results=results,
            seeded_count=len(missing),
            already_applied_count=len(existing),
        )
    finally:
        if locked and cursor is not None:
            cursor.execute(
                "SELECT pg_advisory_unlock(hashtextextended(%s, 0))",
                (_PUBLIC_ACADEMIC_SEED_LOCK,),
            )
        if cursor is not None:
            close_cursor = getattr(cursor, "close", None)
            if callable(close_cursor):
                close_cursor()
        connection.close()


def _direct_profile(profile: Mapping[str, object]) -> tuple[dict[str, object], tuple[str, ...], str]:
    from noticepilot_postgres_persistence import canonical_sha256
    from noticepilot_subscription_profile import load_canonical_board_map, validate_subscription_profile
    root = Path(__file__).resolve().parent
    validated = validate_subscription_profile(profile, canonical_board_map=load_canonical_board_map(root / "configs" / "knu_board_registry.v0.2.json"))
    campuses = validated["campusSelection"]["selectedCampuses"]
    if validated["status"] != "active":
        raise ValueError("unsupported academic direct-feed profile")
    scopes = tuple(
        scope
        for scope, physical_campuses in (
            ("chuncheon_samcheok", {"chuncheon", "samcheok", "dogye"}),
            ("gangneung_wonju", {"gangneung_wonju"}),
        )
        if set(campuses) & physical_campuses
    )
    if not scopes:
        raise ValueError("unsupported academic direct-feed profile")
    return validated, scopes, canonical_sha256(validated)


def _bundles(values: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(values, Sequence) or isinstance(values, str) or not values or len(set(values)) != len(values):
        raise ValueError("invalid subscription bundles")
    allowed = {"spring_summer", "fall_winter"}
    if any(value not in allowed for value in values):
        raise ValueError("invalid subscription bundles")
    return tuple(value for value in ("spring_summer", "fall_winter") if value in values)


def _timestamp(clock: Callable[[], str] | None) -> str:
    raw = clock() if clock is not None else datetime.now(timezone.utc).isoformat()
    if not isinstance(raw, str):
        raise ValueError("invalid subscription time")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid subscription time") from exc
    if parsed.tzinfo is None:
        raise ValueError("invalid subscription time")
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,256}$")


def _token(value: object) -> str:
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        raise ValueError("invalid capability token")
    return value


def _safe_close(connection: object | None) -> None:
    if connection is None:
        return
    try:
        connection.close()
    except Exception:
        pass


def provision_direct_feed(*, database_url: str, subscription_profile: Mapping[str, object], subscription_bundles: Sequence[str], connection_factory: Callable[[], object] | None = None, token_factory: Callable[[], str] | None = None, now: Callable[[], str] | None = None, failure_point: str | None = None) -> ProvisionedDirectFeed:
    from psycopg.types.json import Jsonb
    profile, scopes, fingerprint = _direct_profile(subscription_profile)
    bundles = _bundles(subscription_bundles)
    subscribed_at = _timestamp(now)
    profile_id, revision = str(profile["profileId"]), int(profile["profileRevision"])
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"noticepilot:academic-direct-feed:{profile_id}",))
            cursor.execute("SELECT profile_fingerprint_sha256,payload,status FROM noticepilot.subscription_profile_revision WHERE profile_id=%s AND profile_revision=%s", (profile_id, revision))
            stored = cursor.fetchone()
            if stored is None:
                if revision != 1:
                    raise DirectFeedIntegrityError("direct feed profile conflict")
                cursor.execute("INSERT INTO noticepilot.subscription_profile_revision (profile_id,profile_revision,institution_id,status,profile_fingerprint_sha256,payload,created_at,updated_at) VALUES (%s,%s,%s,'active',%s,%s,%s,%s)", (profile_id,revision,profile["institutionId"],fingerprint,Jsonb(profile),subscribed_at,subscribed_at))
                if failure_point == "after_profile_revision": raise RuntimeError("injected")
                cursor.execute("INSERT INTO noticepilot.subscription_profile_head (profile_id,current_revision,status,updated_at) VALUES (%s,%s,'active',%s)", (profile_id,revision,subscribed_at))
                if failure_point == "after_profile_head": raise RuntimeError("injected")
            elif str(stored[0]) != fingerprint or dict(stored[1]) != profile or stored[2] != "active":
                raise DirectFeedIntegrityError("direct feed profile conflict")
            cursor.execute("SELECT profile_id,current_revision,status FROM noticepilot.subscription_profile_head WHERE profile_id=%s FOR UPDATE", (profile_id,))
            head = cursor.fetchone()
            if not head or int(head[1]) != revision or head[2] != "active" or profile["status"] != "active":
                raise DirectFeedIntegrityError("direct feed profile conflict")
            cursor.execute("SELECT academic_scope_ids,subscription_bundles,subscribed_at FROM noticepilot.academic_subscription_preference WHERE profile_id=%s AND profile_revision=%s", (profile_id,revision))
            pref = cursor.fetchone()
            effective_subscribed_at = subscribed_at
            if pref is None:
                cursor.execute("INSERT INTO noticepilot.academic_subscription_preference (profile_id,profile_revision,academic_scope_ids,subscription_bundles,subscribed_at,created_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s)", (profile_id,revision,Jsonb(list(scopes)),Jsonb(list(bundles)),subscribed_at,subscribed_at,subscribed_at))
                if failure_point == "after_academic_preference": raise RuntimeError("injected")
            elif tuple(pref[0]) != scopes or tuple(pref[1]) != bundles:
                raise DirectFeedIntegrityError("direct feed preference conflict")
            else:
                effective_subscribed_at = str(pref[2])
            cursor.execute("SELECT 1 FROM noticepilot.academic_direct_feed_registration WHERE profile_id=%s", (profile_id,))
            if cursor.fetchone():
                raise DirectFeedIntegrityError("direct feed already exists")
            token = _token((token_factory or (lambda: secrets.token_urlsafe(32)))())
            token_hash = sha256(token.encode("utf-8")).hexdigest()
            feed_id = _opaque("feed")
            cursor.execute("INSERT INTO noticepilot.subscription_feed (feed_id,profile_id,current_snapshot_id,calendar_name,status,token_hash_sha256,token_prefix,token_rotated_at,etag,created_at,updated_at) VALUES (%s,%s,NULL,%s,'active',%s,%s,%s,NULL,%s,%s)", (feed_id,profile_id,profile["calendarName"],token_hash,token_hash[:12],subscribed_at,subscribed_at,subscribed_at))
            if failure_point == "after_subscription_feed": raise RuntimeError("injected")
            cursor.execute("INSERT INTO noticepilot.academic_direct_feed_registration (feed_id,profile_id,created_at) VALUES (%s,%s,%s)", (feed_id,profile_id,subscribed_at))
            if failure_point in {"after_direct_feed_registration", "before_commit"}: raise RuntimeError("injected")
    except DirectFeedIntegrityError:
        raise
    except ValueError:
        raise
    except Exception:
        raise DirectFeedUnavailableError("academic direct-feed database is unavailable") from None
    finally:
        _safe_close(connection)
    return ProvisionedDirectFeed(profile_id, revision, feed_id, f"/calendar/postgres/{token}.ics", token_hash[:12], effective_subscribed_at, "active")


def resolve_direct_feed(*, database_url: str, token: str, connection_factory: Callable[[], object] | None = None) -> ResolvedDirectFeed | None:
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        return None
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        with connection.cursor() as cursor:
            cursor.execute("""SELECT f.feed_id,f.profile_id,f.calendar_name,f.status,r.profile_id,h.current_revision,h.status,p.payload,p.profile_fingerprint_sha256,a.academic_scope_ids,a.subscription_bundles,a.subscribed_at
              FROM noticepilot.subscription_feed f LEFT JOIN noticepilot.academic_direct_feed_registration r ON r.feed_id=f.feed_id
              LEFT JOIN noticepilot.subscription_profile_head h ON h.profile_id=f.profile_id
              LEFT JOIN noticepilot.subscription_profile_revision p ON p.profile_id=h.profile_id AND p.profile_revision=h.current_revision
              LEFT JOIN noticepilot.academic_subscription_preference a ON a.profile_id=h.profile_id AND a.profile_revision=h.current_revision
              WHERE f.token_hash_sha256=%s""", (sha256(token.encode("utf-8")).hexdigest(),))
            row = cursor.fetchone()
        if not row or row[4] is None: return None
        if row[3] != "active" or row[6] != "active": return None
        if row[1] != row[4] or row[5] is None or row[7] is None or row[9] is None: raise DirectFeedIntegrityError("direct feed integrity failed")
        profile, scopes, bundles = dict(row[7]), tuple(row[9]), tuple(row[10])
        if profile.get("status") != "active": return None
        try:
            validated, derived, fingerprint = _direct_profile(profile)
        except Exception:
            raise DirectFeedIntegrityError("direct feed integrity failed") from None
        if fingerprint != row[8] or scopes != derived or any(x not in {"spring_summer","fall_winter"} for x in bundles): raise DirectFeedIntegrityError("direct feed integrity failed")
        return ResolvedDirectFeed(validated, scopes, bundles, str(row[11]), str(row[0]), str(row[2]), str(row[3]))
    except DirectFeedIntegrityError: raise
    except Exception: raise DirectFeedUnavailableError("academic direct-feed database is unavailable") from None
    finally: _safe_close(connection)


def _projected_official_source_url(
    *,
    canonical_source_url: object,
    source_post_id: object,
    source_payload: object,
    projection: Mapping[str, object],
) -> str | None:
    from urllib.parse import parse_qs, urlparse

    if not isinstance(canonical_source_url, str):
        return None
    if (
        isinstance(source_payload, Mapping)
        and source_payload.get("schemaVersion")
        == "noticepilot.publicAcademicBetaSeedRecord.v0.1"
    ):
        try:
            from noticepilot_public_academic_beta_seed import (
                resolve_public_academic_beta_schedule_page,
                validate_public_academic_beta_seed_payload,
            )

            payload = validate_public_academic_beta_seed_payload(source_payload)
            official_schedule_page_url = (
                resolve_public_academic_beta_schedule_page()
            )
        except (ImportError, RuntimeError):
            return None
        if (
            canonical_source_url != official_schedule_page_url
            or payload["officialSchedulePageUrl"] != canonical_source_url
            or payload["parentRowId"] != source_post_id
            or projection.get("sourceUrl") != canonical_source_url
        ):
            return None
        return canonical_source_url

    try:
        parsed = urlparse(canonical_source_url)
        path_match = re.fullmatch(r"/ko/bbs/(\d+)/detail\.do", parsed.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        if (
            parsed.scheme == "https"
            and parsed.hostname == "www.kangwon.ac.kr"
            and not parsed.username
            and not parsed.password
            and not parsed.fragment
            and parsed.port in (None, 443)
            and path_match
            and set(query) == {"pstSn"}
            and len(query["pstSn"]) == 1
            and query["pstSn"][0] == str(source_post_id)
            and query["pstSn"][0].isdigit()
        ):
            return canonical_source_url
    except ValueError:
        return None
    return None


def load_direct_feed_events(*, database_url: str, resolved_feed: ResolvedDirectFeed, connection_factory: Callable[[], object] | None = None):
    from noticepilot_direct_feed_ics import DirectFeedEvent
    from persistence.persisted_academic_eligibility import evaluate_persisted_academic_eligibility
    from zoneinfo import ZoneInfo
    try:
        subscribed = datetime.fromisoformat(resolved_feed.subscribed_at.replace("Z", "+00:00"))
        if subscribed.tzinfo is None:
            raise ValueError("naive subscription time")
        subscribed_date = subscribed.astimezone(ZoneInfo("Asia/Seoul")).date()
    except (TypeError, ValueError):
        raise DirectFeedIntegrityError("direct feed integrity failed") from None
    connection = None
    try:
        connection = connection_factory() if connection_factory else _connect(database_url)
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '10s'"); cursor.execute("SET LOCAL lock_timeout = '3s'")
            cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'"); cursor.execute("SET LOCAL TIME ZONE 'UTC'")
            cursor.execute("""SELECT b.calendar_event_id,b.academic_scope_id,b.subscription_bundle,h.active_revision_id,a.event_payload,a.revision_payload,a.authority_payload,s.canonical_source_url,s.source_post_id,s.payload
              FROM noticepilot.academic_source_event_binding b LEFT JOIN noticepilot.academic_calendar_event_head h ON h.calendar_event_id=b.calendar_event_id
              LEFT JOIN noticepilot.academic_calendar_event_activation a ON a.calendar_event_id=h.calendar_event_id AND a.revision_id=h.active_revision_id
              JOIN noticepilot.source_notice s ON s.source_notice_id=b.source_notice_id
              WHERE b.academic_scope_id = ANY(%s)
                AND b.subscription_bundle = ANY(%s)""", (
                    list(resolved_feed.academic_scope_ids),
                    ["both", *resolved_feed.subscription_bundles],
                ))
            rows=cursor.fetchall()
    except Exception:
        raise DirectFeedUnavailableError("academic direct-feed database is unavailable") from None
    finally: _safe_close(connection)
    try:
        events=[]
        for event_id,scope,bundle,revision_id,event,revision,authority,url,source_post_id,source_payload in rows:
            if revision_id is None or not isinstance(event, Mapping) or not isinstance(revision, Mapping) or not isinstance(authority, Mapping):
                raise DirectFeedIntegrityError("direct feed integrity failed")
            if (event.get("calendarEventId") != event_id or revision.get("calendarEventId") != event_id
                    or revision.get("revisionId") != revision_id or authority.get("calendarEventId") != event_id
                    or authority.get("calendarEventRevisionId") != revision_id):
                raise DirectFeedIntegrityError("direct feed integrity failed")
            if scope not in resolved_feed.academic_scope_ids or (bundle != "both" and bundle not in resolved_feed.subscription_bundles): continue
            context={"calendarEvent":dict(event),"revisions":[dict(revision)],"authorityRecords":[dict(authority)]}
            decision=evaluate_persisted_academic_eligibility(context)
            if not decision.get("eligible") or event.get("status") in {"cancelled","suppressed"}: continue
            projection=dict(revision.get("projection",{})); all_day=bool(projection.get("isAllDay"))
            start=projection.get("normalizedStart"); end=projection.get("normalizedEnd") or start
            official_url = _projected_official_source_url(
                canonical_source_url=url,
                source_post_id=source_post_id,
                source_payload=source_payload,
                projection=projection,
            )
            is_parent_seed_payload = (
                isinstance(source_payload, Mapping)
                and source_payload.get("schemaVersion")
                == "noticepilot.publicAcademicBetaSeedRecord.v0.1"
            )
            approved_seed_ordinals: tuple[int, ...] = ()
            if official_url is not None and is_parent_seed_payload:
                try:
                    from noticepilot_public_academic_beta_seed import (
                        EXPECTED_ORDINALS,
                    )

                    approved_seed_ordinals = EXPECTED_ORDINALS
                except ImportError:
                    pass
            seed_row = (
                source_payload.get("row")
                if isinstance(source_payload, Mapping)
                else None
            )
            is_valid_parent_seed = (
                is_parent_seed_payload
                and official_url is not None
                and isinstance(seed_row, Mapping)
                and seed_row.get("sourceOrdinal") in approved_seed_ordinals
            )
            if all_day:
                if not isinstance(start,str) or not isinstance(end,str) or date.fromisoformat(end) < date.fromisoformat(start): raise DirectFeedIntegrityError("direct feed integrity failed")
                if date.fromisoformat(end) < subscribed_date and not is_valid_parent_seed: continue
            else:
                if not isinstance(start,str) or not isinstance(end,str): raise DirectFeedIntegrityError("direct feed integrity failed")
                start_dt=datetime.fromisoformat(start.replace("Z","+00:00")); end_dt=datetime.fromisoformat(end.replace("Z","+00:00"))
                if start_dt.tzinfo is None or end_dt.tzinfo is None or end_dt < start_dt: raise DirectFeedIntegrityError("direct feed integrity failed")
                if end_dt < subscribed: continue
            description=projection.get("description")
            if official_url: description=((description + "\n") if isinstance(description,str) and description else "") + f"출처: {official_url}"
            events.append(DirectFeedEvent(str(event_id),int(revision.get("sequence",0)),str(projection.get("title","")),description,official_url,all_day,start if all_day else None,end if all_day else None,None if all_day else start,None if all_day else end,str(revision.get("recordedAt"))))
        return tuple(events)
    except DirectFeedIntegrityError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError):
        raise DirectFeedIntegrityError("direct feed integrity failed") from None


def render_direct_feed(*, database_url: str, token: str, connection_factory: Callable[[], object] | None = None) -> RenderedDirectFeed | None:
    resolved=resolve_direct_feed(database_url=database_url, token=token, connection_factory=connection_factory)
    if resolved is None: return None
    legacy_events=load_direct_feed_events(database_url=database_url, resolved_feed=resolved, connection_factory=connection_factory)
    from noticepilot_direct_feed_merge import (
        DirectFeedMergeIntegrityError,
        DirectFeedMergeUnavailableError,
        load_legacy_direct_feed_merge_records,
        merge_direct_feed_records,
    )
    from noticepilot_qrs_direct_feed import (
        QrsDirectFeedIntegrityError,
        QrsDirectFeedUnavailableError,
        load_qrs_direct_feed_records,
    )
    try:
        legacy_records=load_legacy_direct_feed_merge_records(
            database_url=database_url,
            legacy_events=legacy_events,
            connection_factory=connection_factory,
        )
        qrs_records=load_qrs_direct_feed_records(
            database_url=database_url,
            resolved_feed=resolved,
            connection_factory=connection_factory,
        )
        events=merge_direct_feed_records(legacy_records, qrs_records)
    except (DirectFeedMergeIntegrityError, QrsDirectFeedIntegrityError):
        raise DirectFeedIntegrityError("direct feed integrity failed") from None
    except (DirectFeedMergeUnavailableError, QrsDirectFeedUnavailableError):
        raise DirectFeedUnavailableError("academic direct-feed database is unavailable") from None
    from noticepilot_direct_feed_ics import serialize_direct_feed_ics
    return RenderedDirectFeed(serialize_direct_feed_ics(calendar_name=resolved.calendar_name, events=events),len(events))
