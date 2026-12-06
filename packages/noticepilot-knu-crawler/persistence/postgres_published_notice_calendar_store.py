"""Atomic PostgreSQL store for list-only published-notice calendar entries."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from noticepilot_published_notice_calendar import (
    AUTHORIZED_BOARD_IDS,
    AUTHORIZED_BOARD_ORDER,
    AUTHORIZED_INSTITUTION_ID,
    COLLECTION_CHECKPOINT_SCHEMA,
    ListingCheckpointUpdate,
    ListingCollectionCheckpoint,
    NoticeListing,
    PublishedNoticeCalendarEntry,
    PublishedNoticeCalendarError,
    PublishedNoticeCalendarProjection,
    project_notice_listing,
    transition_published_notice_entry,
)
from noticepilot_published_notice_campus import (
    PublishedNoticeCampusCompanion,
    PublishedNoticeCampusError,
    PublishedNoticeCampusPreference,
)
_ENTRY_TABLE = "noticepilot.published_notice_calendar_entry"
_CHECKPOINT_TABLE = "noticepilot.published_notice_collection_checkpoint"
_CAMPUS_PREFERENCE_REVISION_TABLE = (
    "noticepilot.published_notice_feed_campus_preference_revision"
)
_CAMPUS_PREFERENCE_HEAD_TABLE = (
    "noticepilot.published_notice_feed_campus_preference_head"
)
_CAMPUS_PREFERENCE_REVISION_SCHEMA = (
    "noticepilot.publishedNoticeCampusPreferenceRevision.v0.1"
)
_FEED_ID_RE = re.compile(r"feed_[0-9a-f]{32}")


class PublishedNoticeCalendarStoreError(RuntimeError):
    """Redacted base error for validation and database failures."""


class PublishedNoticeCalendarStoreConflict(PublishedNoticeCalendarStoreError):
    """The persisted checkpoint generation does not match the caller's CAS."""


class PublishedNoticeCalendarStoreIntegrityError(PublishedNoticeCalendarStoreError):
    """Persisted state or a database invariant is invalid."""


@dataclass(frozen=True, slots=True)
class PublishedNoticePersistResult:
    inserted: int
    updated: int
    unchanged: int
    stale: int
    conflicts: int
    preserved: int
    checkpoint_advanced: bool


@dataclass(frozen=True, slots=True)
class PublishedNoticeObservationBatchItem:
    institution_id: str
    board_id: str
    listings: tuple[NoticeListing, ...]
    checkpoint_update: ListingCheckpointUpdate | None


@dataclass(frozen=True, slots=True)
class PublishedNoticeCampusPreferenceRevision:
    feed_id: str
    preference_revision: int
    preference: PublishedNoticeCampusPreference
    payload_fingerprint_sha256: str
    created_at: str
    head_updated_at: str

    def __post_init__(self) -> None:
        if (
            _FEED_ID_RE.fullmatch(self.feed_id) is None
            or type(self.preference_revision) is not int
            or self.preference_revision < 1
            or not isinstance(self.preference, PublishedNoticeCampusPreference)
            or re.fullmatch(r"[0-9a-f]{64}", self.payload_fingerprint_sha256)
            is None
            or _canonical_timestamp(self.created_at) != self.created_at
            or _canonical_timestamp(self.head_updated_at) != self.head_updated_at
            or datetime.fromisoformat(self.head_updated_at.replace("Z", "+00:00"))
            < datetime.fromisoformat(self.created_at.replace("Z", "+00:00"))
        ):
            raise PublishedNoticeCalendarStoreIntegrityError(
                "published notice campus preference revision is invalid"
            )


def _validate_scope(institution_id: object, board_id: object) -> tuple[str, str]:
    if (
        institution_id != AUTHORIZED_INSTITUTION_ID
        or not isinstance(board_id, str)
        or board_id not in AUTHORIZED_BOARD_IDS
    ):
        raise PublishedNoticeCalendarStoreError("published notice store scope is invalid")
    return AUTHORIZED_INSTITUTION_ID, board_id


def _canonical_timestamp(value: object) -> str:
    try:
        parsed = (
            value
            if isinstance(value, datetime)
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError) as error:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice timestamp is invalid"
        ) from error
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _canonical_date(value: object) -> str:
    try:
        parsed = value if isinstance(value, date) else date.fromisoformat(str(value))
    except (TypeError, ValueError) as error:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice date is invalid"
        ) from error
    return parsed.isoformat()


def _frontier_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as error:
            raise PublishedNoticeCalendarStoreIntegrityError(
                "published notice checkpoint is invalid"
            ) from error
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice checkpoint is invalid"
        )
    return tuple(value)


def _entry_projection(entry: PublishedNoticeCalendarEntry) -> PublishedNoticeCalendarProjection:
    return PublishedNoticeCalendarProjection(
        institution_id=entry.institution_id,
        board_id=entry.board_id,
        notice_id=entry.notice_id,
        uid=entry.uid,
        summary=entry.summary,
        start_date=entry.start_date,
        source_url=entry.source_url,
        observed_at=entry.last_observed_at,
        campus=entry.campus,
    )


def _campus_companion_from_row(values: tuple[object, ...]) -> PublishedNoticeCampusCompanion | None:
    if values == (None, None, None, None):
        return None
    schema_version, scope, campus_ids, source_label = values
    if isinstance(campus_ids, str):
        try:
            campus_ids = json.loads(campus_ids)
        except ValueError as error:
            raise PublishedNoticeCalendarStoreIntegrityError(
                "published notice campus companion is invalid"
            ) from error
    if not isinstance(campus_ids, list):
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice campus companion is invalid"
        )
    try:
        return PublishedNoticeCampusCompanion(
            schema_version=str(schema_version),
            scope=str(scope),  # type: ignore[arg-type]
            campuses=tuple(campus_ids),
            source_label=source_label,
        )
    except (PublishedNoticeCampusError, TypeError, ValueError) as error:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice campus companion is invalid"
        ) from error


def _entry_from_row(row: object) -> PublishedNoticeCalendarEntry:
    if not isinstance(row, tuple) or len(row) != 16:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice entry is invalid"
        )
    try:
        companion = _campus_companion_from_row(row[12:16])
        entry = PublishedNoticeCalendarEntry(
            schema_version=str(row[0]),
            institution_id=str(row[1]),
            board_id=str(row[2]),
            notice_id=str(row[3]),
            uid=str(row[4]),
            summary=str(row[5]),
            start_date=_canonical_date(row[6]),
            source_url=str(row[7]),
            sequence=int(row[8]),
            first_observed_at=_canonical_timestamp(row[9]),
            last_observed_at=_canonical_timestamp(row[10]),
            last_changed_at=_canonical_timestamp(row[11]),
            campus=companion,
        )
        validation = transition_published_notice_entry(entry, _entry_projection(entry))
    except (PublishedNoticeCalendarError, TypeError, ValueError) as error:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice entry is invalid"
        ) from error
    if validation.state != "unchanged" or validation.entry != entry:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice entry is invalid"
        )
    return entry


def _preference_from_row(row: object) -> PublishedNoticeCampusPreference:
    if not isinstance(row, tuple) or len(row) != 4:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice campus preference is invalid"
        )
    schema_version, selected_campuses, include_all, include_unknown = row
    if isinstance(selected_campuses, str):
        try:
            selected_campuses = json.loads(selected_campuses)
        except ValueError as error:
            raise PublishedNoticeCalendarStoreIntegrityError(
                "published notice campus preference is invalid"
            ) from error
    if not isinstance(selected_campuses, list):
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice campus preference is invalid"
        )
    try:
        return PublishedNoticeCampusPreference(
            schema_version=str(schema_version),
            selected_campuses=tuple(selected_campuses),
            include_all=include_all,
            include_unknown=include_unknown,
        )
    except (PublishedNoticeCampusError, TypeError, ValueError) as error:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice campus preference is invalid"
        ) from error


def _preference_payload(
    preference: PublishedNoticeCampusPreference,
) -> dict[str, object]:
    return {
        "schemaVersion": preference.schema_version,
        "selectedCampuses": list(preference.selected_campuses),
        "includeAll": preference.include_all,
        "includeUnknown": preference.include_unknown,
    }


def _preference_revision_from_row(
    feed_id: str,
    row: object,
) -> PublishedNoticeCampusPreferenceRevision:
    if not isinstance(row, tuple) or len(row) != 10:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice campus preference revision is invalid"
        )
    (
        revision,
        revision_schema,
        preference_schema,
        selected_campuses,
        include_all,
        include_unknown,
        payload,
        fingerprint,
        created_at,
        head_updated_at,
    ) = row
    if isinstance(selected_campuses, str):
        try:
            selected_campuses = json.loads(selected_campuses)
        except ValueError as error:
            raise PublishedNoticeCalendarStoreIntegrityError(
                "published notice campus preference revision is invalid"
            ) from error
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as error:
            raise PublishedNoticeCalendarStoreIntegrityError(
                "published notice campus preference revision is invalid"
            ) from error
    if (
        type(revision) is not int
        or revision < 1
        or revision_schema != _CAMPUS_PREFERENCE_REVISION_SCHEMA
        or not isinstance(selected_campuses, list)
    ):
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice campus preference revision is invalid"
        )
    preference = _preference_from_row(
        (
            preference_schema,
            selected_campuses,
            include_all,
            include_unknown,
        )
    )
    if payload != _preference_payload(preference):
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice campus preference revision is invalid"
        )
    return PublishedNoticeCampusPreferenceRevision(
        feed_id=feed_id,
        preference_revision=revision,
        preference=preference,
        payload_fingerprint_sha256=str(fingerprint),
        created_at=_canonical_timestamp(created_at),
        head_updated_at=_canonical_timestamp(head_updated_at),
    )


def _checkpoint_from_row(row: object) -> ListingCollectionCheckpoint:
    if not isinstance(row, tuple) or len(row) != 8:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice checkpoint is invalid"
        )
    try:
        return ListingCollectionCheckpoint(
            schema_version=str(row[0]),
            institution_id=str(row[1]),
            board_id=str(row[2]),
            generation=int(row[3]),
            bootstrap_completed=row[4],
            frontier_notice_ids=_frontier_tuple(row[5]),
            last_clean_at=_canonical_timestamp(row[6]),
            updated_at=_canonical_timestamp(row[7]),
        )
    except (PublishedNoticeCalendarError, TypeError, ValueError) as error:
        raise PublishedNoticeCalendarStoreIntegrityError(
            "published notice checkpoint is invalid"
        ) from error


class PostgresPublishedNoticeCalendarStore:
    def __init__(
        self,
        database_url: str,
        connection_factory: Callable[[], Any] | None = None,
    ) -> None:
        if not isinstance(database_url, str) or not database_url:
            raise PublishedNoticeCalendarStoreError(
                "published notice database configuration is invalid"
            )
        if connection_factory is not None and not callable(connection_factory):
            raise PublishedNoticeCalendarStoreError(
                "published notice database configuration is invalid"
            )
        self.database_url = database_url
        self._connection_factory = connection_factory

    def _connect(self) -> Any:
        try:
            if self._connection_factory is not None:
                return self._connection_factory()
            import psycopg

            return psycopg.connect(
                self.database_url,
                connect_timeout=5,
                application_name="noticepilot_published_notice_calendar_v01",
            )
        except PublishedNoticeCalendarStoreError:
            raise
        except Exception as error:
            raise PublishedNoticeCalendarStoreError(
                "published notice database operation failed"
            ) from error

    @staticmethod
    def _configure_transaction(cursor: Any) -> None:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cursor.execute("SET LOCAL statement_timeout = '10s'")
        cursor.execute("SET LOCAL lock_timeout = '3s'")
        cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")

    @staticmethod
    def _jsonb(value: object) -> Any:
        from psycopg.types.json import Jsonb

        return Jsonb(value)

    @staticmethod
    def _raise_database_error(error: Exception) -> None:
        sqlstate = getattr(error, "sqlstate", None)
        if sqlstate in {"23503", "23505", "23514", "55000"}:
            raise PublishedNoticeCalendarStoreIntegrityError(
                "published notice database invariant failed"
            ) from error
        raise PublishedNoticeCalendarStoreError(
            "published notice database operation failed"
        ) from error

    @staticmethod
    def _select_entry(cursor: Any, identity: tuple[str, str, str]) -> PublishedNoticeCalendarEntry | None:
        cursor.execute(
            f"""
            SELECT schema_version, institution_id, board_id, notice_id, uid,
                   summary, start_date, source_url, sequence,
                   first_observed_at, last_observed_at, last_changed_at,
                   campus_schema_version, campus_scope, campus_ids,
                   campus_source_label
            FROM {_ENTRY_TABLE}
            WHERE institution_id = %s AND board_id = %s AND notice_id = %s
            FOR UPDATE
            """,
            identity,
        )
        row = cursor.fetchone()
        return None if row is None else _entry_from_row(row)

    @staticmethod
    def _select_checkpoint(
        cursor: Any,
        institution_id: str,
        board_id: str,
        *,
        for_update: bool,
    ) -> ListingCollectionCheckpoint | None:
        suffix = " FOR UPDATE" if for_update else ""
        cursor.execute(
            f"""
            SELECT schema_version, institution_id, board_id, generation,
                   bootstrap_completed, frontier_notice_ids,
                   last_clean_at, updated_at
            FROM {_CHECKPOINT_TABLE}
            WHERE institution_id = %s AND board_id = %s{suffix}
            """,
            (institution_id, board_id),
        )
        row = cursor.fetchone()
        return None if row is None else _checkpoint_from_row(row)

    @staticmethod
    def _prepare_observations(
        institution_id: str,
        board_id: str,
        listings: Sequence[NoticeListing],
        checkpoint_update: ListingCheckpointUpdate | None,
    ) -> tuple[PublishedNoticeCalendarProjection, ...]:
        _validate_scope(institution_id, board_id)
        if isinstance(listings, (str, bytes)) or not isinstance(listings, Sequence):
            raise PublishedNoticeCalendarStoreError(
                "published notice observations are invalid"
            )
        projections: list[PublishedNoticeCalendarProjection] = []
        identities: set[tuple[str, str, str]] = set()
        for item in listings:
            if not isinstance(item, NoticeListing):
                raise PublishedNoticeCalendarStoreError(
                    "published notice observations are invalid"
                )
            try:
                projection = project_notice_listing(item)
            except PublishedNoticeCalendarError as error:
                raise PublishedNoticeCalendarStoreError(
                    "published notice observations are invalid"
                ) from error
            identity = (
                projection.institution_id,
                projection.board_id,
                projection.notice_id,
            )
            if identity != (institution_id, board_id, projection.notice_id):
                raise PublishedNoticeCalendarStoreError(
                    "published notice observation scope is invalid"
                )
            if identity in identities:
                raise PublishedNoticeCalendarStoreError(
                    "published notice observation identity is duplicated"
                )
            identities.add(identity)
            projections.append(projection)
        if checkpoint_update is not None and (
            not isinstance(checkpoint_update, ListingCheckpointUpdate)
            or checkpoint_update.institution_id != institution_id
            or checkpoint_update.board_id != board_id
            or checkpoint_update.bootstrap_completed is not True
        ):
            raise PublishedNoticeCalendarStoreError(
                "published notice checkpoint scope is invalid"
            )
        return tuple(
            sorted(
                projections,
                key=lambda item: (
                    item.institution_id.encode("utf-8"),
                    item.board_id.encode("utf-8"),
                    item.notice_id.encode("utf-8"),
                ),
            )
        )

    @staticmethod
    def _insert_entry(cursor: Any, entry: PublishedNoticeCalendarEntry) -> None:
        from psycopg.types.json import Jsonb

        campus = entry.campus
        cursor.execute(
            f"""
            INSERT INTO {_ENTRY_TABLE} (
              schema_version, institution_id, board_id, notice_id, uid,
              summary, start_date, source_url, sequence, first_observed_at,
              last_observed_at, last_changed_at, campus_schema_version,
              campus_scope, campus_ids, campus_source_label
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s
            )
            """,
            (
                entry.schema_version,
                entry.institution_id,
                entry.board_id,
                entry.notice_id,
                entry.uid,
                entry.summary,
                entry.start_date,
                entry.source_url,
                entry.sequence,
                entry.first_observed_at,
                entry.last_observed_at,
                entry.last_changed_at,
                None if campus is None else campus.schema_version,
                None if campus is None else campus.scope,
                None if campus is None else Jsonb(list(campus.campuses)),
                None if campus is None else campus.source_label,
            ),
        )

    @staticmethod
    def _update_entry(cursor: Any, entry: PublishedNoticeCalendarEntry) -> None:
        from psycopg.types.json import Jsonb

        campus = entry.campus
        cursor.execute(
            f"""
            UPDATE {_ENTRY_TABLE}
            SET summary = %s,
                start_date = %s,
                source_url = %s,
                sequence = %s,
                last_observed_at = %s,
                last_changed_at = %s,
                campus_schema_version = %s,
                campus_scope = %s,
                campus_ids = %s,
                campus_source_label = %s
            WHERE institution_id = %s AND board_id = %s AND notice_id = %s
            """,
            (
                entry.summary,
                entry.start_date,
                entry.source_url,
                entry.sequence,
                entry.last_observed_at,
                entry.last_changed_at,
                None if campus is None else campus.schema_version,
                None if campus is None else campus.scope,
                None if campus is None else Jsonb(list(campus.campuses)),
                None if campus is None else campus.source_label,
                entry.institution_id,
                entry.board_id,
                entry.notice_id,
            ),
        )

    def _advance_checkpoint(
        self,
        cursor: Any,
        update: ListingCheckpointUpdate,
    ) -> bool:
        current = self._select_checkpoint(
            cursor,
            update.institution_id,
            update.board_id,
            for_update=True,
        )
        if current is None:
            if update.expected_generation is not None:
                raise PublishedNoticeCalendarStoreConflict(
                    "published notice checkpoint generation conflict"
                )
            cursor.execute(
                f"""
                INSERT INTO {_CHECKPOINT_TABLE} (
                  schema_version, institution_id, board_id, generation,
                  bootstrap_completed, frontier_notice_ids,
                  last_clean_at, updated_at
                ) VALUES (%s, %s, %s, 1, TRUE, %s, %s, %s)
                """,
                (
                    COLLECTION_CHECKPOINT_SCHEMA,
                    update.institution_id,
                    update.board_id,
                    self._jsonb(list(update.next_frontier_notice_ids)),
                    update.observed_at,
                    update.observed_at,
                ),
            )
            return True

        exact_retry_generation = (
            (
                update.expected_generation is None
                and current.generation == 1
            )
            or (
                update.expected_generation is not None
                and current.generation == update.expected_generation + 1
            )
        )
        if (
            exact_retry_generation
            and current.frontier_notice_ids == update.next_frontier_notice_ids
            and current.last_clean_at == update.observed_at
            and current.updated_at == update.observed_at
        ):
            return False
        if update.expected_generation != current.generation:
            raise PublishedNoticeCalendarStoreConflict(
                "published notice checkpoint generation conflict"
            )
        current_time = datetime.fromisoformat(
            current.last_clean_at.replace("Z", "+00:00")
        )
        update_time = datetime.fromisoformat(update.observed_at.replace("Z", "+00:00"))
        if update_time <= current_time:
            raise PublishedNoticeCalendarStoreConflict(
                "published notice checkpoint generation conflict"
            )
        cursor.execute(
            f"""
            UPDATE {_CHECKPOINT_TABLE}
            SET generation = generation + 1,
                frontier_notice_ids = %s,
                last_clean_at = %s,
                updated_at = %s
            WHERE institution_id = %s AND board_id = %s
            """,
            (
                self._jsonb(list(update.next_frontier_notice_ids)),
                update.observed_at,
                update.observed_at,
                update.institution_id,
                update.board_id,
            ),
        )
        return True

    def _apply_prepared_observations(
        self,
        cursor: Any,
        *,
        institution_id: str,
        board_id: str,
        projections: tuple[PublishedNoticeCalendarProjection, ...],
        checkpoint_update: ListingCheckpointUpdate | None,
        reject_nonclean: bool,
    ) -> PublishedNoticePersistResult:
        counts = {
            "inserted": 0,
            "updated": 0,
            "unchanged": 0,
            "stale": 0,
            "conflicts": 0,
        }
        if checkpoint_update is not None:
            scope_lock = (
                f"noticepilot:published-notice-checkpoint:"
                f"{institution_id}:{board_id}"
            )
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (scope_lock,),
            )
        for projection in projections:
            identity_lock = (
                f"noticepilot:published-notice-entry:"
                f"{projection.institution_id}:{projection.board_id}:"
                f"{projection.notice_id}"
            )
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (identity_lock,),
            )

        cursor.execute(
            f"""
            SELECT notice_id
            FROM {_ENTRY_TABLE}
            WHERE institution_id = %s AND board_id = %s
            """,
            (institution_id, board_id),
        )
        existing_scope_ids = {str(row[0]) for row in cursor.fetchall()}
        incoming_ids = {item.notice_id for item in projections}
        preserved = len(existing_scope_ids - incoming_ids)

        for projection in projections:
            identity = (
                projection.institution_id,
                projection.board_id,
                projection.notice_id,
            )
            current = self._select_entry(cursor, identity)
            try:
                transition = transition_published_notice_entry(current, projection)
            except PublishedNoticeCalendarError as error:
                raise PublishedNoticeCalendarStoreIntegrityError(
                    "published notice transition failed"
                ) from error
            if reject_nonclean and transition.state in {"stale", "conflict"}:
                raise PublishedNoticeCalendarStoreConflict(
                    "published notice batch contains a non-clean transition"
                )
            count_key = (
                "conflicts" if transition.state == "conflict" else transition.state
            )
            counts[count_key] += 1
            if transition.state == "inserted":
                self._insert_entry(cursor, transition.entry)
            elif transition.state == "updated":
                self._update_entry(cursor, transition.entry)
            elif transition.state == "unchanged" and transition.entry != current:
                self._update_entry(cursor, transition.entry)

        checkpoint_advanced = (
            False
            if checkpoint_update is None
            else self._advance_checkpoint(cursor, checkpoint_update)
        )
        return PublishedNoticePersistResult(
            inserted=counts["inserted"],
            updated=counts["updated"],
            unchanged=counts["unchanged"],
            stale=counts["stale"],
            conflicts=counts["conflicts"],
            preserved=preserved,
            checkpoint_advanced=checkpoint_advanced,
        )

    def apply_observation_batch(
        self,
        *,
        observations: Sequence[PublishedNoticeObservationBatchItem],
    ) -> tuple[PublishedNoticePersistResult, ...]:
        if (
            isinstance(observations, (str, bytes))
            or not isinstance(observations, Sequence)
            or not observations
        ):
            raise PublishedNoticeCalendarStoreError(
                "published notice observation batch is invalid"
            )
        prepared: list[
            tuple[
                PublishedNoticeObservationBatchItem,
                tuple[PublishedNoticeCalendarProjection, ...],
            ]
        ] = []
        board_ids: list[str] = []
        scopes: set[tuple[str, str]] = set()
        for item in observations:
            if not isinstance(item, PublishedNoticeObservationBatchItem):
                raise PublishedNoticeCalendarStoreError(
                    "published notice observation batch is invalid"
                )
            scope = _validate_scope(item.institution_id, item.board_id)
            if scope in scopes or item.checkpoint_update is None:
                raise PublishedNoticeCalendarStoreError(
                    "published notice observation batch is invalid"
                )
            scopes.add(scope)
            board_ids.append(item.board_id)
            prepared.append(
                (
                    item,
                    self._prepare_observations(
                        item.institution_id,
                        item.board_id,
                        item.listings,
                        item.checkpoint_update,
                    ),
                )
            )
        selected = set(board_ids)
        if tuple(board_ids) != tuple(
            board_id for board_id in AUTHORIZED_BOARD_ORDER if board_id in selected
        ):
            raise PublishedNoticeCalendarStoreError(
                "published notice observation batch order is invalid"
            )

        connection = self._connect()
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure_transaction(cursor)
                    return tuple(
                        self._apply_prepared_observations(
                            cursor,
                            institution_id=item.institution_id,
                            board_id=item.board_id,
                            projections=projections,
                            checkpoint_update=item.checkpoint_update,
                            reject_nonclean=True,
                        )
                        for item, projections in prepared
                    )
        except (
            PublishedNoticeCalendarStoreConflict,
            PublishedNoticeCalendarStoreIntegrityError,
        ):
            raise
        except Exception as error:
            self._raise_database_error(error)
        finally:
            connection.close()

    def apply_observations(
        self,
        *,
        institution_id: str,
        board_id: str,
        listings: Sequence[NoticeListing],
        checkpoint_update: ListingCheckpointUpdate | None,
    ) -> PublishedNoticePersistResult:
        projections = self._prepare_observations(
            institution_id,
            board_id,
            listings,
            checkpoint_update,
        )
        connection = self._connect()
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure_transaction(cursor)
                    return self._apply_prepared_observations(
                        cursor,
                        institution_id=institution_id,
                        board_id=board_id,
                        projections=projections,
                        checkpoint_update=checkpoint_update,
                        reject_nonclean=False,
                    )
        except (
            PublishedNoticeCalendarStoreConflict,
            PublishedNoticeCalendarStoreIntegrityError,
        ):
            raise
        except Exception as error:
            self._raise_database_error(error)
        finally:
            connection.close()

    def load_checkpoint(
        self,
        institution_id: str,
        board_id: str,
    ) -> ListingCollectionCheckpoint | None:
        institution_id, board_id = _validate_scope(institution_id, board_id)
        connection = self._connect()
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure_transaction(cursor)
                    return self._select_checkpoint(
                        cursor,
                        institution_id,
                        board_id,
                        for_update=False,
                    )
        except PublishedNoticeCalendarStoreIntegrityError:
            raise
        except Exception as error:
            self._raise_database_error(error)
        finally:
            connection.close()

    def list_entries(
        self,
        institution_id: str,
        board_ids: Sequence[str],
    ) -> tuple[PublishedNoticeCalendarEntry, ...]:
        if (
            institution_id != AUTHORIZED_INSTITUTION_ID
            or isinstance(board_ids, (str, bytes))
            or not isinstance(board_ids, Sequence)
            or not board_ids
            or any(
                not isinstance(board_id, str)
                or board_id not in AUTHORIZED_BOARD_IDS
                for board_id in board_ids
            )
            or len(set(board_ids)) != len(board_ids)
        ):
            raise PublishedNoticeCalendarStoreError(
                "published notice store scope is invalid"
            )
        connection = self._connect()
        try:
            with connection.transaction():
                with connection.cursor() as cursor:
                    self._configure_transaction(cursor)
                    cursor.execute(
                        f"""
                        SELECT schema_version, institution_id, board_id, notice_id,
                               uid, summary, start_date, source_url, sequence,
                               first_observed_at, last_observed_at, last_changed_at,
                               campus_schema_version, campus_scope, campus_ids,
                               campus_source_label
                        FROM {_ENTRY_TABLE}
                        WHERE institution_id = %s AND board_id = ANY(%s)
                        ORDER BY start_date, uid, institution_id, board_id, notice_id
                        """,
                        (institution_id, list(board_ids)),
                    )
                    return tuple(_entry_from_row(row) for row in cursor.fetchall())
        except PublishedNoticeCalendarStoreIntegrityError:
            raise
        except Exception as error:
            self._raise_database_error(error)
        finally:
            connection.close()


    @staticmethod
    def _select_current_campus_preference_revision(
        cursor: Any,
        feed_id: str,
        *,
        for_update: bool,
    ) -> PublishedNoticeCampusPreferenceRevision | None:
        suffix = " FOR UPDATE OF h" if for_update else ""
        cursor.execute(
            f"""
            SELECT h.current_revision,
                   r.revision_schema_version,
                   r.preference_schema_version,
                   r.selected_campuses,
                   r.include_all,
                   r.include_unknown,
                   r.preference_payload,
                   r.payload_fingerprint_sha256,
                   r.created_at,
                   h.updated_at
            FROM {_CAMPUS_PREFERENCE_HEAD_TABLE} AS h
            JOIN {_CAMPUS_PREFERENCE_REVISION_TABLE} AS r
              ON r.feed_id = h.feed_id
             AND r.preference_revision = h.current_revision
            WHERE h.feed_id = %s{suffix}
            """,
            (feed_id,),
        )
        row = cursor.fetchone()
        return (
            None
            if row is None
            else _preference_revision_from_row(feed_id, row)
        )


    def load_campus_preference_revision(
        self,
        feed_id: str,
    ) -> PublishedNoticeCampusPreferenceRevision | None:
        if not isinstance(feed_id, str) or _FEED_ID_RE.fullmatch(feed_id) is None:
            raise PublishedNoticeCalendarStoreError(
                "published notice campus preference is invalid"
            )
        connection = self._connect()
        try:
            with connection.transaction(), connection.cursor() as cursor:
                self._configure_transaction(cursor)
                return self._select_current_campus_preference_revision(
                    cursor,
                    feed_id,
                    for_update=False,
                )
        except PublishedNoticeCalendarStoreIntegrityError:
            raise
        except Exception as error:
            self._raise_database_error(error)
        finally:
            connection.close()

    def load_campus_preference(
        self,
        feed_id: str,
    ) -> PublishedNoticeCampusPreference | None:
        revision = self.load_campus_preference_revision(feed_id)
        return None if revision is None else revision.preference

__all__ = [
    "PostgresPublishedNoticeCalendarStore",
    "PublishedNoticeCalendarStoreConflict",
    "PublishedNoticeCalendarStoreError",
    "PublishedNoticeCalendarStoreIntegrityError",
    "PublishedNoticeCampusPreferenceRevision",
    "PublishedNoticePersistResult",
]
