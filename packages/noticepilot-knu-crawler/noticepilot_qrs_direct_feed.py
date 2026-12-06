"""Read-only QRS authority receipts projected for direct-feed merging."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import re
from typing import Any, Callable, Mapping, Protocol
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from noticepilot_direct_feed_ics import DirectFeedEvent
from noticepilot_postgres_persistence import canonical_json_bytes, canonical_sha256
from persistence.academic_companion_store import (
    validate_calendar_event_payload,
    validate_calendar_event_revision_payload,
)
from persistence.persisted_academic_eligibility import (
    evaluate_persisted_academic_eligibility,
)
from runtime.academic_revision_authority_adapter import (
    validate_academic_calendar_revision_authority,
)


class ResolvedAcademicFeedView(Protocol):
    academic_scope_ids: tuple[str, ...]
    subscription_bundles: tuple[str, ...]
    subscribed_at: str


@dataclass(frozen=True)
class DirectFeedMergeRecord:
    event: DirectFeedEvent
    active_revision_id: str
    academic_scope_id: str
    subscription_bundle: str
    projection_fingerprint_sha256: str


class QrsDirectFeedError(RuntimeError):
    pass


class QrsDirectFeedIntegrityError(QrsDirectFeedError):
    pass


class QrsDirectFeedUnavailableError(QrsDirectFeedError):
    pass


_INTEGRITY_MESSAGE = "QRS direct-feed storage integrity failed"
_UNAVAILABLE_MESSAGE = "QRS direct-feed database is unavailable"
_RECEIPT_ID = re.compile(r"^acadactrcpt_[0-9a-f]{32}$")
_BINDING_ID = re.compile(r"^acadauthbind_[0-9a-f]{32}$")
_CAPTURE_ITEM_ID = re.compile(r"^accliveitem_[0-9a-f]{32}$")
_PARENT_ROW_ID = re.compile(r"^acadparentrow_[0-9a-f]{32}$")
_EVENT_ID = re.compile(r"^evt_[0-9a-f]{32}$")
_REVISION_ID = re.compile(r"^evrev_[0-9a-f]{32}$")
_SOURCE_LINK_ID = re.compile(r"^evsrc_[0-9a-f]{32}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SCOPES = ("chuncheon_samcheok", "gangneung_wonju")
_USER_BUNDLES = ("spring_summer", "fall_winter")
_EVENT_BUNDLES = frozenset({"spring_summer", "fall_winter", "both"})
_TERMS = frozenset({"spring", "summer", "fall", "winter"})
_PUBLISHABLE_RESOLUTIONS = frozenset({"exact_match", "strict_extension_match"})
_RESOLUTIONS = frozenset({
    "exact_match",
    "strict_extension_match",
    "live_correction_match",
    "unresolved",
    "ambiguous",
    "scope_conflict",
    "semantic_conflict",
    "insufficient_bundle_evidence",
})
_REVIEW_STATES = frozenset({"auto_confirmed", "requires_review"})
_SOURCE_STATUSES = frozenset({
    "published_official_url",
    "published_safe_list_fallback",
    "withheld",
    "absent",
})
_PUBLIC_SOURCE_STATUSES = frozenset({
    "published_official_url",
    "published_safe_list_fallback",
})
_PROJECTION_KEYS = frozenset({
    "title",
    "startDate",
    "endDate",
    "academicYear",
    "academicScopeId",
    "primaryTerm",
    "subscriptionBundle",
})

_ROW_COLUMNS = (
    "r_receipt_id", "r_binding_id", "r_event_identity_key",
    "r_calendar_event_id", "r_source_link_id", "r_active_revision_id",
    "r_head_generation", "r_activation_status",
    "r_projection_fingerprint_sha256", "r_receipt_payload",
    "r_receipt_fingerprint_sha256",
    "i_event_identity_key", "i_calendar_event_id", "i_institution_id",
    "i_academic_year", "i_parent_row_id", "i_academic_scope_id",
    "i_identity_payload", "i_identity_fingerprint_sha256",
    "b_binding_id", "b_capture_item_id", "b_parent_document_id",
    "b_parent_row_id", "b_resolution_status", "b_academic_year",
    "b_academic_scope_id", "b_primary_term", "b_occurrence_term",
    "b_occurrence_season", "b_term_memberships", "b_subscription_bundle",
    "b_operational_title", "b_operational_start", "b_operational_end",
    "b_resolution_review_state", "b_auto_activation_eligible",
    "b_source_publication_status", "b_representative_url",
    "b_matching_policy_version", "b_term_policy_version", "b_warning_codes",
    "b_evidence", "b_binding_fingerprint_sha256",
    "ci_capture_item_id", "ci_pst_sn", "ci_source_url", "ci_source_record",
    "ci_record_fingerprint", "c_institution_id", "c_board_id",
    "c_academic_scope_id",
    "l_source_link_id", "l_binding_id", "l_event_identity_key",
    "l_calendar_event_id", "l_capture_item_id", "l_source_identity_key",
    "l_observed_source_url", "l_representative_url",
    "l_source_publication_status", "l_evidence",
    "l_link_fingerprint_sha256",
    "h_calendar_event_id", "h_active_revision_id", "h_head_generation",
    "ra_revision_id", "ra_calendar_event_id", "ra_head_generation",
    "ra_event_payload", "ra_revision_payload", "ra_authority_payload",
    "ra_event_digest_valid", "ra_revision_digest_valid",
    "ra_authority_digest_valid",
    "a_revision_id", "a_calendar_event_id", "a_head_generation",
    "a_event_payload", "a_revision_payload", "a_authority_payload",
    "a_event_digest_valid", "a_revision_digest_valid",
    "a_authority_digest_valid",
)

_QUERY = """
SELECT
  r.receipt_id AS r_receipt_id,
  r.binding_id AS r_binding_id,
  r.event_identity_key AS r_event_identity_key,
  r.calendar_event_id AS r_calendar_event_id,
  r.source_link_id AS r_source_link_id,
  r.active_revision_id AS r_active_revision_id,
  r.head_generation AS r_head_generation,
  r.activation_status AS r_activation_status,
  r.projection_fingerprint_sha256 AS r_projection_fingerprint_sha256,
  r.receipt_payload AS r_receipt_payload,
  r.receipt_fingerprint_sha256 AS r_receipt_fingerprint_sha256,
  i.event_identity_key AS i_event_identity_key,
  i.calendar_event_id AS i_calendar_event_id,
  i.institution_id AS i_institution_id,
  i.academic_year AS i_academic_year,
  i.parent_row_id AS i_parent_row_id,
  i.academic_scope_id AS i_academic_scope_id,
  i.identity_payload AS i_identity_payload,
  i.identity_fingerprint_sha256 AS i_identity_fingerprint_sha256,
  b.binding_id AS b_binding_id,
  b.capture_item_id AS b_capture_item_id,
  b.parent_document_id AS b_parent_document_id,
  b.parent_row_id AS b_parent_row_id,
  b.resolution_status AS b_resolution_status,
  b.academic_year AS b_academic_year,
  b.academic_scope_id AS b_academic_scope_id,
  b.primary_term AS b_primary_term,
  b.occurrence_term AS b_occurrence_term,
  b.occurrence_season AS b_occurrence_season,
  b.term_memberships AS b_term_memberships,
  b.subscription_bundle AS b_subscription_bundle,
  b.operational_title AS b_operational_title,
  b.operational_start::text AS b_operational_start,
  b.operational_end::text AS b_operational_end,
  b.resolution_review_state AS b_resolution_review_state,
  b.auto_activation_eligible AS b_auto_activation_eligible,
  b.source_publication_status AS b_source_publication_status,
  b.representative_url AS b_representative_url,
  b.matching_policy_version AS b_matching_policy_version,
  b.term_policy_version AS b_term_policy_version,
  b.warning_codes AS b_warning_codes,
  b.evidence AS b_evidence,
  b.binding_fingerprint_sha256 AS b_binding_fingerprint_sha256,
  ci.capture_item_id AS ci_capture_item_id,
  ci.pst_sn AS ci_pst_sn,
  ci.source_url AS ci_source_url,
  ci.source_record AS ci_source_record,
  ci.record_fingerprint AS ci_record_fingerprint,
  c.institution_id AS c_institution_id,
  c.board_id AS c_board_id,
  c.academic_scope_id AS c_academic_scope_id,
  l.source_link_id AS l_source_link_id,
  l.binding_id AS l_binding_id,
  l.event_identity_key AS l_event_identity_key,
  l.calendar_event_id AS l_calendar_event_id,
  l.capture_item_id AS l_capture_item_id,
  l.source_identity_key AS l_source_identity_key,
  l.observed_source_url AS l_observed_source_url,
  l.representative_url AS l_representative_url,
  l.source_publication_status AS l_source_publication_status,
  l.evidence AS l_evidence,
  l.link_fingerprint_sha256 AS l_link_fingerprint_sha256,
  h.calendar_event_id AS h_calendar_event_id,
  h.active_revision_id AS h_active_revision_id,
  h.head_generation AS h_head_generation,
  ra.revision_id AS ra_revision_id,
  ra.calendar_event_id AS ra_calendar_event_id,
  ra.head_generation AS ra_head_generation,
  ra.event_payload AS ra_event_payload,
  ra.revision_payload AS ra_revision_payload,
  ra.authority_payload AS ra_authority_payload,
  ra.event_digest =
    encode(sha256(convert_to(ra.event_payload::text, 'UTF8')), 'hex')
    AS ra_event_digest_valid,
  ra.revision_digest =
    encode(sha256(convert_to(ra.revision_payload::text, 'UTF8')), 'hex')
    AS ra_revision_digest_valid,
  ra.authority_digest =
    encode(sha256(convert_to(ra.authority_payload::text, 'UTF8')), 'hex')
    AS ra_authority_digest_valid,
  a.revision_id AS a_revision_id,
  a.calendar_event_id AS a_calendar_event_id,
  a.head_generation AS a_head_generation,
  a.event_payload AS a_event_payload,
  a.revision_payload AS a_revision_payload,
  a.authority_payload AS a_authority_payload,
  a.event_digest =
    encode(sha256(convert_to(a.event_payload::text, 'UTF8')), 'hex')
    AS a_event_digest_valid,
  a.revision_digest =
    encode(sha256(convert_to(a.revision_payload::text, 'UTF8')), 'hex')
    AS a_revision_digest_valid,
  a.authority_digest =
    encode(sha256(convert_to(a.authority_payload::text, 'UTF8')), 'hex')
    AS a_authority_digest_valid
FROM noticepilot.academic_authority_activation_receipt AS r
LEFT JOIN noticepilot.academic_authority_event_identity AS i
  ON i.event_identity_key = r.event_identity_key
 AND i.calendar_event_id = r.calendar_event_id
LEFT JOIN noticepilot.academic_live_source_authority_binding AS b
  ON b.binding_id = r.binding_id
LEFT JOIN noticepilot.academic_authority_source_link AS l
  ON l.source_link_id = r.source_link_id
 AND l.binding_id = r.binding_id
 AND l.event_identity_key = r.event_identity_key
 AND l.calendar_event_id = r.calendar_event_id
LEFT JOIN noticepilot.academic_live_source_capture_item AS ci
  ON ci.capture_item_id = b.capture_item_id
 AND ci.capture_item_id = l.capture_item_id
LEFT JOIN noticepilot.academic_live_source_capture AS c
  ON c.capture_row_id = ci.capture_row_id
LEFT JOIN noticepilot.academic_calendar_event_activation AS ra
  ON ra.calendar_event_id = r.calendar_event_id
 AND ra.revision_id = r.active_revision_id
LEFT JOIN noticepilot.academic_calendar_event_head AS h
  ON h.calendar_event_id = r.calendar_event_id
LEFT JOIN noticepilot.academic_calendar_event_activation AS a
  ON a.calendar_event_id = h.calendar_event_id
 AND a.revision_id = h.active_revision_id
WHERE b.academic_scope_id = ANY(%s)
  AND b.subscription_bundle = ANY(%s)
ORDER BY r.calendar_event_id, r.active_revision_id, r.receipt_id
"""


def _integrity() -> QrsDirectFeedIntegrityError:
    return QrsDirectFeedIntegrityError(_INTEGRITY_MESSAGE)


def _mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            raise _integrity() from None
        if isinstance(parsed, Mapping):
            return parsed
    raise _integrity()


def _list(value: object) -> list[object]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            raise _integrity() from None
        if isinstance(parsed, list):
            return parsed
    raise _integrity()


def _same(left: object, right: object) -> bool:
    return canonical_json_bytes(left) == canonical_json_bytes(right)


def _positive_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _integrity()
    return value


def _date_text(value: object) -> str:
    if isinstance(value, datetime):
        raise _integrity()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        raise _integrity()
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise _integrity() from None


def _timestamp_text(value: object) -> str:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise _integrity() from None
    else:
        raise _integrity()
    if parsed.tzinfo is None:
        raise _integrity()
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_url(value: object, *, board: str, pst_sn: str, status: str) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.netloc != "www.kangwon.ac.kr":
        return False
    if parsed.params or parsed.fragment:
        return False
    query = parse_qs(parsed.query, keep_blank_values=True)
    if status == "published_safe_list_fallback":
        return parsed.path == f"/ko/bbs/{board}/list.do" and not query
    return (
        status == "published_official_url"
        and parsed.path == f"/ko/bbs/{board}/detail.do"
        and set(query) == {"pstSn"}
        and query["pstSn"] == [pst_sn]
    )


def _validate_resolved_feed(
    resolved_feed: ResolvedAcademicFeedView,
) -> tuple[tuple[str, ...], tuple[str, ...], date]:
    scopes = getattr(resolved_feed, "academic_scope_ids", None)
    bundles = getattr(resolved_feed, "subscription_bundles", None)
    subscribed_at = getattr(resolved_feed, "subscribed_at", None)
    if (
        not isinstance(scopes, tuple)
        or scopes not in (
            ("chuncheon_samcheok",),
            ("gangneung_wonju",),
            ("chuncheon_samcheok", "gangneung_wonju"),
        )
        or not isinstance(bundles, tuple)
        or bundles not in (
            ("spring_summer",),
            ("fall_winter",),
            ("spring_summer", "fall_winter"),
        )
    ):
        raise _integrity()
    try:
        parsed = datetime.fromisoformat(str(subscribed_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise _integrity() from None
    if parsed.tzinfo is None:
        raise _integrity()
    return scopes, bundles, parsed.astimezone(ZoneInfo("Asia/Seoul")).date()


def _row_mapping(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        if not set(_ROW_COLUMNS).issubset(value):
            raise _integrity()
        return {key: value[key] for key in _ROW_COLUMNS}
    if not isinstance(value, (tuple, list)) or len(value) != len(_ROW_COLUMNS):
        raise _integrity()
    return dict(zip(_ROW_COLUMNS, value, strict=True))


def _binding_payload(row: Mapping[str, object]) -> dict[str, object]:
    return {
        "bindingId": row["b_binding_id"],
        "captureItemId": row["b_capture_item_id"],
        "parentDocumentId": row["b_parent_document_id"],
        "matchingPolicyVersion": row["b_matching_policy_version"],
        "termPolicyVersion": row["b_term_policy_version"],
        "parentRowId": row["b_parent_row_id"],
        "resolutionStatus": row["b_resolution_status"],
        "academicYear": row["b_academic_year"],
        "academicScopeId": row["b_academic_scope_id"],
        "primaryTerm": row["b_primary_term"],
        "occurrenceTerm": row["b_occurrence_term"],
        "occurrenceSeason": row["b_occurrence_season"],
        "termMemberships": _list(row["b_term_memberships"]),
        "subscriptionBundle": row["b_subscription_bundle"],
        "operationalTitle": row["b_operational_title"],
        "operationalStart": (
            None
            if row["b_operational_start"] is None
            else _date_text(row["b_operational_start"])
        ),
        "operationalEnd": (
            None
            if row["b_operational_end"] is None
            else _date_text(row["b_operational_end"])
        ),
        "resolutionReviewState": row["b_resolution_review_state"],
        "autoActivationEligible": row["b_auto_activation_eligible"],
        "sourcePublicationStatus": row["b_source_publication_status"],
        "representativeUrl": row["b_representative_url"],
        "warningCodes": _list(row["b_warning_codes"]),
        "evidence": dict(_mapping(row["b_evidence"])),
    }


def _validate_receipt_and_relations(row: Mapping[str, object]) -> None:
    if (
        not isinstance(row["r_receipt_id"], str)
        or not _RECEIPT_ID.fullmatch(row["r_receipt_id"])
        or not isinstance(row["r_binding_id"], str)
        or not _BINDING_ID.fullmatch(row["r_binding_id"])
        or not isinstance(row["r_event_identity_key"], str)
        or not _SHA256.fullmatch(row["r_event_identity_key"])
        or not isinstance(row["r_calendar_event_id"], str)
        or not _EVENT_ID.fullmatch(row["r_calendar_event_id"])
        or not isinstance(row["r_source_link_id"], str)
        or not _SOURCE_LINK_ID.fullmatch(row["r_source_link_id"])
        or not isinstance(row["r_active_revision_id"], str)
        or not _REVISION_ID.fullmatch(row["r_active_revision_id"])
        or row["r_activation_status"] not in {"created", "activated", "reused"}
        or not isinstance(row["r_projection_fingerprint_sha256"], str)
        or not _SHA256.fullmatch(row["r_projection_fingerprint_sha256"])
    ):
        raise _integrity()
    _positive_int(row["r_head_generation"])
    if row["r_receipt_id"] != (
        "acadactrcpt_"
        + canonical_sha256({"bindingId": row["r_binding_id"]})[:32]
    ):
        raise _integrity()

    required_presence = (
        "i_event_identity_key", "b_binding_id", "l_source_link_id",
        "ci_capture_item_id", "c_institution_id", "h_calendar_event_id",
        "ra_revision_id", "a_revision_id",
    )
    if any(row[key] is None for key in required_presence):
        raise _integrity()

    receipt_payload = {
        "bindingId": row["r_binding_id"],
        "eventIdentityKey": row["r_event_identity_key"],
        "calendarEventId": row["r_calendar_event_id"],
        "sourceLinkId": row["r_source_link_id"],
        "activeRevisionId": row["r_active_revision_id"],
        "headGeneration": row["r_head_generation"],
        "activationStatus": row["r_activation_status"],
        "projectionFingerprintSha256": row[
            "r_projection_fingerprint_sha256"
        ],
    }
    if (
        not _same(_mapping(row["r_receipt_payload"]), receipt_payload)
        or canonical_sha256(receipt_payload)
        != row["r_receipt_fingerprint_sha256"]
    ):
        raise _integrity()

    identity_payload = {
        "institutionId": row["i_institution_id"],
        "academicYear": row["i_academic_year"],
        "parentRowId": row["i_parent_row_id"],
        "academicScopeId": row["i_academic_scope_id"],
    }
    identity_fingerprint = canonical_sha256(identity_payload)
    if (
        row["i_event_identity_key"] != row["r_event_identity_key"]
        or row["i_calendar_event_id"] != row["r_calendar_event_id"]
        or not _same(_mapping(row["i_identity_payload"]), identity_payload)
        or row["i_identity_fingerprint_sha256"] != identity_fingerprint
        or row["i_event_identity_key"] != identity_fingerprint
        or row["i_institution_id"] != "kangwon.ac.kr"
        or row["i_academic_year"] != 2026
        or row["i_academic_scope_id"] not in _SCOPES
        or not isinstance(row["i_parent_row_id"], str)
        or not _PARENT_ROW_ID.fullmatch(row["i_parent_row_id"])
    ):
        raise _integrity()

    binding = _binding_payload(row)
    natural = {
        "captureItemId": row["b_capture_item_id"],
        "parentDocumentId": row["b_parent_document_id"],
        "matchingPolicyVersion": row["b_matching_policy_version"],
        "termPolicyVersion": row["b_term_policy_version"],
    }
    expected_binding_id = "acadauthbind_" + canonical_sha256(natural)[:32]
    if (
        row["b_binding_id"] != row["r_binding_id"]
        or row["b_binding_id"] != expected_binding_id
        or not isinstance(row["b_capture_item_id"], str)
        or not _CAPTURE_ITEM_ID.fullmatch(row["b_capture_item_id"])
        or canonical_sha256(binding) != row["b_binding_fingerprint_sha256"]
        or row["b_parent_row_id"] != row["i_parent_row_id"]
        or row["b_academic_year"] != row["i_academic_year"]
        or row["b_academic_scope_id"] != row["i_academic_scope_id"]
        or row["b_resolution_status"] not in _RESOLUTIONS
        or row["b_resolution_review_state"] not in _REVIEW_STATES
        or type(row["b_auto_activation_eligible"]) is not bool
        or row["b_source_publication_status"] not in _SOURCE_STATUSES
        or row["b_primary_term"] not in _TERMS
        or row["b_subscription_bundle"] not in _EVENT_BUNDLES
    ):
        raise _integrity()

    source_record = dict(_mapping(row["ci_source_record"]))
    capture_evidence = _mapping(_mapping(row["b_evidence"]).get("captureItem"))
    board = row["c_board_id"]
    pst_sn = row["ci_pst_sn"]
    if (
        row["ci_capture_item_id"] != row["b_capture_item_id"]
        or row["c_institution_id"] != "kangwon.ac.kr"
        or board not in {"714", "873"}
        or not isinstance(pst_sn, str)
        or not pst_sn.isdigit()
        or row["c_academic_scope_id"] != row["b_academic_scope_id"]
        or (board == "714" and row["b_academic_scope_id"] != _SCOPES[0])
        or (board == "873" and row["b_academic_scope_id"] != _SCOPES[1])
        or canonical_sha256(source_record) != row["ci_record_fingerprint"]
        or capture_evidence.get("captureItemIdentity")
        != row["ci_capture_item_id"]
        or capture_evidence.get("institutionId") != "kangwon.ac.kr"
        or capture_evidence.get("boardId") != board
        or capture_evidence.get("pstSn") != pst_sn
        or capture_evidence.get("academicScopeId")
        != row["b_academic_scope_id"]
        or capture_evidence.get("sourceUrl") != row["ci_source_url"]
        or row["b_operational_title"] != source_record.get("ttl")
        or _date_text(row["b_operational_start"])
        != _date_text(source_record.get("etc1Cn"))
        or _date_text(row["b_operational_end"])
        != _date_text(source_record.get("etc3Cn"))
    ):
        raise _integrity()

    nested_evidence = {
        "bindingFingerprintSha256": row["b_binding_fingerprint_sha256"],
        "captureRecordFingerprintSha256": row["ci_record_fingerprint"],
        "sourceRecord": source_record,
    }
    link_evidence = {
        "bindingId": row["b_binding_id"],
        "bindingFingerprintSha256": row["b_binding_fingerprint_sha256"],
        "captureItemId": row["b_capture_item_id"],
        "sourceIdentityKey": row["l_source_identity_key"],
        "observedSourceUrl": row["ci_source_url"],
        "representativeUrl": row["b_representative_url"],
        "sourcePublicationStatus": row["b_source_publication_status"],
        "evidence": nested_evidence,
    }
    expected_source_identity = f"kangwon.ac.kr:{board}:{pst_sn}"
    if (
        row["l_source_link_id"] != row["r_source_link_id"]
        or row["l_binding_id"] != row["b_binding_id"]
        or row["l_event_identity_key"] != row["r_event_identity_key"]
        or row["l_calendar_event_id"] != row["r_calendar_event_id"]
        or row["l_capture_item_id"] != row["b_capture_item_id"]
        or row["l_source_identity_key"] != expected_source_identity
        or row["l_observed_source_url"] != row["ci_source_url"]
        or row["l_representative_url"] != row["b_representative_url"]
        or row["l_source_publication_status"]
        != row["b_source_publication_status"]
        or not _same(_mapping(row["l_evidence"]), link_evidence)
        or canonical_sha256(link_evidence) != row["l_link_fingerprint_sha256"]
        or not _safe_url(
            row["l_observed_source_url"],
            board=str(board),
            pst_sn=str(pst_sn),
            status=str(row["l_source_publication_status"]),
        )
        or not _safe_url(
            row["l_representative_url"],
            board=str(board),
            pst_sn=str(pst_sn),
            status=str(row["l_source_publication_status"]),
        )
    ):
        raise _integrity()


def _validate_projection(
    projection: object, row: Mapping[str, object] | None = None,
) -> Mapping[str, object]:
    value = _mapping(projection)
    if set(value) != _PROJECTION_KEYS:
        raise _integrity()
    title = value.get("title")
    if not isinstance(title, str) or not title.strip():
        raise _integrity()
    start = _date_text(value.get("startDate"))
    end = _date_text(value.get("endDate"))
    if end < start:
        raise _integrity()
    if (
        isinstance(value.get("academicYear"), bool)
        or value.get("academicYear") != 2026
        or value.get("academicScopeId") not in _SCOPES
        or value.get("primaryTerm") not in _TERMS
        or value.get("subscriptionBundle") not in _EVENT_BUNDLES
    ):
        raise _integrity()
    if row is not None and (
        title != row["b_operational_title"]
        or start != _date_text(row["b_operational_start"])
        or end != _date_text(row["b_operational_end"])
        or value.get("academicYear") != row["b_academic_year"]
        or value.get("academicScopeId") != row["b_academic_scope_id"]
        or value.get("primaryTerm") != row["b_primary_term"]
        or value.get("subscriptionBundle") != row["b_subscription_bundle"]
    ):
        raise _integrity()
    return value


def _activation(
    row: Mapping[str, object], prefix: str, *, binding_projection: bool,
) -> tuple[Mapping[str, object], Mapping[str, object], Mapping[str, object]]:
    event = _mapping(row[f"{prefix}_event_payload"])
    revision = _mapping(row[f"{prefix}_revision_payload"])
    authority = _mapping(row[f"{prefix}_authority_payload"])
    try:
        validate_calendar_event_payload(event)
        validate_calendar_event_revision_payload(revision)
        validate_academic_calendar_revision_authority(authority)
    except Exception:
        raise _integrity() from None
    if (
        row[f"{prefix}_event_digest_valid"] is not True
        or row[f"{prefix}_revision_digest_valid"] is not True
        or row[f"{prefix}_authority_digest_valid"] is not True
        or event.get("calendarEventId") != row[f"{prefix}_calendar_event_id"]
        or event.get("activeRevisionId") != row[f"{prefix}_revision_id"]
        or revision.get("calendarEventId") != row[f"{prefix}_calendar_event_id"]
        or revision.get("revisionId") != row[f"{prefix}_revision_id"]
        or authority.get("calendarEventId") != row[f"{prefix}_calendar_event_id"]
        or authority.get("calendarEventRevisionId")
        != row[f"{prefix}_revision_id"]
        or not _same(event.get("projection"), revision.get("projection"))
        or event.get("revisionNumber") != revision.get("revisionNumber")
        or event.get("sequence") != revision.get("sequence")
        or (
            binding_projection
            and authority.get("academicCalendarScopeId")
            != row["b_academic_scope_id"]
        )
        or (
            binding_projection
            and row["r_activation_status"] != "reused"
            and authority.get("representativeSourcePublicationStatus")
            != row["b_source_publication_status"]
        )
    ):
        raise _integrity()
    _validate_projection(event.get("projection"), row if binding_projection else None)
    return event, revision, authority


def _validate_activation_chain(
    row: Mapping[str, object],
) -> tuple[
    bool,
    Mapping[str, object],
    Mapping[str, object],
    Mapping[str, object],
]:
    if (
        row["h_calendar_event_id"] != row["r_calendar_event_id"]
        or not isinstance(row["h_active_revision_id"], str)
        or not _REVISION_ID.fullmatch(row["h_active_revision_id"])
        or row["ra_revision_id"] != row["r_active_revision_id"]
        or row["ra_calendar_event_id"] != row["r_calendar_event_id"]
        or row["a_revision_id"] != row["h_active_revision_id"]
        or row["a_calendar_event_id"] != row["h_calendar_event_id"]
    ):
        raise _integrity()
    receipt_event, receipt_revision, receipt_authority = _activation(
        row, "ra", binding_projection=True,
    )
    current_event, current_revision, current_authority = _activation(
        row, "a", binding_projection=False,
    )
    if (
        _positive_int(row["r_head_generation"])
        != _positive_int(row["ra_head_generation"])
        or _positive_int(row["h_head_generation"])
        != _positive_int(row["a_head_generation"])
        or canonical_sha256(receipt_event.get("projection"))
        != row["r_projection_fingerprint_sha256"]
    ):
        raise _integrity()

    is_direct = (
        receipt_event.get("canonicalCandidateId") == row["r_binding_id"]
        and receipt_revision.get("sourceCandidateId") == row["r_binding_id"]
        and receipt_authority.get("representativeSourceLinkId")
        == row["r_source_link_id"]
    )
    status = row["r_activation_status"]
    expected_kind = {"created": "created", "activated": "extension"}.get(status)
    if expected_kind is not None:
        if not is_direct or receipt_revision.get("kind") != expected_kind:
            raise _integrity()
    elif (
        status != "reused"
        or receipt_revision.get("kind") not in {"created", "extension"}
        or receipt_event.get("canonicalCandidateId") == row["r_binding_id"]
        or receipt_revision.get("sourceCandidateId") == row["r_binding_id"]
        or receipt_authority.get("representativeSourceLinkId")
        == row["r_source_link_id"]
    ):
        raise _integrity()

    current = row["r_active_revision_id"] == row["h_active_revision_id"]
    if current:
        if (
            row["r_head_generation"] != row["h_head_generation"]
            or row["r_head_generation"] != row["a_head_generation"]
            or not _same(receipt_event, current_event)
            or not _same(receipt_revision, current_revision)
            or not _same(receipt_authority, current_authority)
        ):
            raise _integrity()
    elif row["r_head_generation"] == row["h_head_generation"]:
        raise _integrity()
    return current and is_direct, current_event, current_revision, current_authority


def _is_publishable(row: Mapping[str, object]) -> bool:
    return (
        row["b_resolution_status"] in _PUBLISHABLE_RESOLUTIONS
        and row["b_resolution_review_state"] == "auto_confirmed"
        and row["b_auto_activation_eligible"] is True
        and row["b_academic_year"] == 2026
        and row["b_academic_scope_id"] in _SCOPES
        and row["b_subscription_bundle"] in _EVENT_BUNDLES
        and row["b_source_publication_status"] in _PUBLIC_SOURCE_STATUSES
        and isinstance(row["b_representative_url"], str)
    )


def _to_record(
    row: Mapping[str, object],
    event: Mapping[str, object],
    revision: Mapping[str, object],
    authority: Mapping[str, object],
    *,
    scopes: tuple[str, ...],
    bundles: tuple[str, ...],
    subscription_date: date,
) -> DirectFeedMergeRecord | None:
    scope = str(row["b_academic_scope_id"])
    bundle = str(row["b_subscription_bundle"])
    projection = _validate_projection(event.get("projection"), row)
    if scope not in scopes:
        return None
    if bundle != "both" and bundle not in bundles:
        return None
    if _date_text(projection["endDate"]) < subscription_date.isoformat():
        return None
    if event.get("status") in {"cancelled", "suppressed"}:
        return None
    eligibility = evaluate_persisted_academic_eligibility({
        "calendarEvent": event,
        "revisions": [revision],
        "authorityRecords": [authority],
    })
    if eligibility.get("eligible") is not True:
        return None
    representative_url = str(row["b_representative_url"])
    return DirectFeedMergeRecord(
        event=DirectFeedEvent(
            calendar_event_id=str(row["h_calendar_event_id"]),
            sequence=int(revision["sequence"]),
            summary=str(projection["title"]),
            description=f"출처: {representative_url}",
            canonical_source_url=representative_url,
            all_day=True,
            start_date=str(projection["startDate"]),
            end_date=str(projection["endDate"]),
            start_at=None,
            end_at=None,
            revision_recorded_at=_timestamp_text(revision["recordedAt"]),
        ),
        active_revision_id=str(row["h_active_revision_id"]),
        academic_scope_id=scope,
        subscription_bundle=bundle,
        projection_fingerprint_sha256=str(
            row["r_projection_fingerprint_sha256"]
        ),
    )


def _records_from_rows(
    raw_rows: object,
    resolved_feed: ResolvedAcademicFeedView,
) -> tuple[DirectFeedMergeRecord, ...]:
    scopes, bundles, subscription_date = _validate_resolved_feed(resolved_feed)
    if not isinstance(raw_rows, (tuple, list)):
        raise _integrity()
    groups: dict[
        tuple[str, str],
        list[tuple[Mapping[str, object], Mapping[str, object],
                   Mapping[str, object], Mapping[str, object]]],
    ] = {}
    for raw_row in raw_rows:
        row = _row_mapping(raw_row)
        _validate_receipt_and_relations(row)
        direct, event, revision, authority = _validate_activation_chain(row)
        if (
            row["r_active_revision_id"] != row["h_active_revision_id"]
            or not _is_publishable(row)
            or not direct
        ):
            continue
        key = (str(row["h_calendar_event_id"]), str(row["h_active_revision_id"]))
        groups.setdefault(key, []).append((row, event, revision, authority))

    records: list[DirectFeedMergeRecord] = []
    for key in sorted(groups):
        direct_rows = groups[key]
        if len(direct_rows) > 1:
            raise _integrity()
        row, event, revision, authority = direct_rows[0]
        record = _to_record(
            row,
            event,
            revision,
            authority,
            scopes=scopes,
            bundles=bundles,
            subscription_date=subscription_date,
        )
        if record is not None:
            records.append(record)
    return tuple(sorted(
        records,
        key=lambda record: (
            record.event.start_date or "",
            record.event.calendar_event_id,
        ),
    ))


def _connect(database_url: str) -> object:
    if not isinstance(database_url, str) or not database_url:
        raise RuntimeError("database unavailable")
    import psycopg  # pylint: disable=import-outside-toplevel

    return psycopg.connect(
        database_url,
        connect_timeout=5,
        application_name="noticepilot_qrs_direct_feed_v01",
    )


def load_qrs_direct_feed_records(
    *,
    database_url: str,
    resolved_feed: ResolvedAcademicFeedView,
    connection_factory: Callable[[], object] | None = None,
) -> tuple[DirectFeedMergeRecord, ...]:
    scopes, bundles, _subscription_date = _validate_resolved_feed(resolved_feed)
    connection = None
    try:
        connection = (
            connection_factory()
            if connection_factory is not None
            else _connect(database_url)
        )
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute("SET LOCAL statement_timeout = '10s'")
                cursor.execute("SET LOCAL lock_timeout = '3s'")
                cursor.execute(
                    "SET LOCAL idle_in_transaction_session_timeout = '10s'"
                )
                cursor.execute("SET LOCAL TIME ZONE 'UTC'")
                cursor.execute(
                    _QUERY,
                    (list(scopes), ["both", *bundles]),
                )
                rows = cursor.fetchall()
        return _records_from_rows(rows, resolved_feed)
    except QrsDirectFeedIntegrityError:
        raise
    except Exception:
        raise QrsDirectFeedUnavailableError(_UNAVAILABLE_MESSAGE) from None
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


__all__ = [
    "DirectFeedMergeRecord",
    "QrsDirectFeedError",
    "QrsDirectFeedIntegrityError",
    "QrsDirectFeedUnavailableError",
    "ResolvedAcademicFeedView",
    "load_qrs_direct_feed_records",
]
