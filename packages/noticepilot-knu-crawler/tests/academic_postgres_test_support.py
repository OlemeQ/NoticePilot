"""Fixtures and guards shared by real-PostgreSQL academic runtime tests."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "tests" / "fixtures" / "academic-postgres-runtime-v0.1.json"


def postgres_test_enabled() -> bool:
    return (
        os.environ.get("NOTICEPILOT_TEST_POSTGRES") == "true"
        and bool(os.environ.get("NOTICEPILOT_ACADEMIC_DATABASE_URL"))
    )


def require_safe_test_database(connection: Any) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        row = cursor.fetchone()
    name = str(row[0]) if row else ""
    if name != "noticepilot_test" and not name.endswith("_test"):
        raise RuntimeError("academic PostgreSQL tests require a *_test database")


def require_postgres_17_test_database(connection: Any) -> None:
    require_safe_test_database(connection)
    with connection.cursor() as cursor:
        cursor.execute("SHOW server_version_num")
        row = cursor.fetchone()
    version = int(row[0]) if row else 0
    if version < 170000 or version >= 180000:
        raise RuntimeError("published notice tests require PostgreSQL 17")


def clear_published_notice_calendar(connection: Any) -> None:
    require_postgres_17_test_database(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            "TRUNCATE noticepilot.published_notice_collection_checkpoint, "
            "noticepilot.published_notice_calendar_entry"
        )
    connection.commit()


def clear_published_notice_subscription(connection: Any) -> None:
    require_postgres_17_test_database(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            "TRUNCATE noticepilot.published_notice_feed_campus_preference_head, "
            "noticepilot.published_notice_feed_campus_preference_revision, "
            "noticepilot.published_notice_feed_campus_preference, "
            "noticepilot.published_notice_feed_registration, "
            "noticepilot.subscription_feed, "
            "noticepilot.subscription_profile_head, "
            "noticepilot.subscription_profile_revision CASCADE"
        )
    connection.commit()


def clear_academic_runtime(connection: Any) -> None:
    require_safe_test_database(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            "TRUNCATE noticepilot.academic_authority_activation_receipt, "
            "noticepilot.academic_authority_source_link, "
            "noticepilot.academic_authority_event_identity, "
            "noticepilot.academic_calendar_event_head, "
            "noticepilot.academic_calendar_event_activation CASCADE"
        )
    connection.commit()


def clear_academic_qrs_test_state(connection: Any) -> None:
    require_safe_test_database(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            TRUNCATE
              noticepilot.academic_authority_activation_receipt,
              noticepilot.academic_authority_source_link,
              noticepilot.academic_authority_event_identity,
              noticepilot.academic_direct_feed_registration,
              noticepilot.subscription_feed,
              noticepilot.academic_subscription_preference,
              noticepilot.subscription_profile_head,
              noticepilot.subscription_profile_revision,
              noticepilot.academic_calendar_event_head,
              noticepilot.academic_calendar_event_activation,
              noticepilot.academic_source_event_binding,
              noticepilot.source_notice,
              noticepilot.academic_live_source_authority_binding,
              noticepilot.academic_parent_schedule_row,
              noticepilot.academic_parent_document,
              noticepilot.academic_live_source_capture_item,
              noticepilot.academic_live_source_capture
            CASCADE
            """
        )
    connection.commit()


def load_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _opaque(prefix: str, nibble: str) -> str:
    return f"{prefix}_{nibble * 32}"


def activation_payload(
    *,
    event_nibble: str = "a",
    revision_nibble: str = "b",
    previous_revision_id: str | None = None,
    revision_number: int = 1,
    head_generation: int | None = None,
    review_state: str = "auto_confirmed",
    has_valid_normalized_date: bool = True,
    has_authoritative_operational_date: bool = True,
    representative_source_publication_status: str = "published_official_url",
) -> dict[str, Any]:
    fixture = load_fixture()
    event = deepcopy(fixture["calendarEvent"])
    revision = deepcopy(fixture["revision"])
    authority = deepcopy(fixture["authority"])
    event_id = _opaque("evt", event_nibble)
    revision_id = _opaque("evrev", revision_nibble)
    event["calendarEventId"] = event_id
    event["activeRevisionId"] = revision_id
    event["revisionNumber"] = revision_number
    event["version"] = revision_number
    revision["calendarEventId"] = event_id
    revision["revisionId"] = revision_id
    revision["previousRevisionId"] = previous_revision_id
    revision["revisionNumber"] = revision_number
    revision["sequence"] = revision_number - 1
    authority["calendarEventId"] = event_id
    authority["calendarEventRevisionId"] = revision_id
    authority["reviewState"] = review_state
    authority["hasValidNormalizedDate"] = has_valid_normalized_date
    authority["hasAuthoritativeOperationalDate"] = has_authoritative_operational_date
    authority["representativeSourcePublicationStatus"] = representative_source_publication_status
    authority["representativeSourceLinkId"] = (
        None
        if representative_source_publication_status == "absent"
        else _opaque("evsrc", "c")
    )
    return {
        "calendarEvent": event,
        "revision": revision,
        "authority": authority,
        "expectedActiveRevisionId": previous_revision_id,
        "expectedHeadGeneration": head_generation,
    }
