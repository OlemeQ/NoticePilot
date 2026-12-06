from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import unittest

from noticepilot_postgres_persistence import canonical_sha256

from noticepilot_qrs_direct_feed import (
    DirectFeedMergeRecord,
    QrsDirectFeedIntegrityError,
    QrsDirectFeedUnavailableError,
    load_qrs_direct_feed_records,
)


ROOT = Path(__file__).resolve().parents[1]
PARENT_DOCUMENT_ID = "knu-2026-academic-calendar"
PARENT_ROW_ID = "acadparentrow_" + "1" * 32
EVENT_ID = "evt_" + "2" * 32
REVISION_ID = "evrev_" + "3" * 32
SOURCE_URL = "https://www.kangwon.ac.kr/ko/bbs/714/detail.do?pstSn=991"


@dataclass(frozen=True)
class Feed:
    academic_scope_ids: tuple[str, ...] = ("chuncheon_samcheok",)
    subscription_bundles: tuple[str, ...] = ("fall_winter",)
    subscribed_at: str = "2026-07-27T00:00:00Z"


class _Transaction:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.statements: list[str] = []
        self.executions: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, values=None):
        self.statements.append(statement)
        self.executions.append((statement, values))

    def fetchall(self):
        return deepcopy(self.rows)


class _Connection:
    def __init__(self, rows):
        self.cursor_value = _Cursor(rows)
        self.closed = False

    def transaction(self):
        return _Transaction()

    def cursor(self):
        return self.cursor_value

    def close(self):
        self.closed = True


def _binding_payload(row):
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
        "termMemberships": row["b_term_memberships"],
        "subscriptionBundle": row["b_subscription_bundle"],
        "operationalTitle": row["b_operational_title"],
        "operationalStart": row["b_operational_start"],
        "operationalEnd": row["b_operational_end"],
        "resolutionReviewState": row["b_resolution_review_state"],
        "autoActivationEligible": row["b_auto_activation_eligible"],
        "sourcePublicationStatus": row["b_source_publication_status"],
        "representativeUrl": row["b_representative_url"],
        "warningCodes": row["b_warning_codes"],
        "evidence": row["b_evidence"],
    }


def _refresh_binding(row):
    natural = {
        "captureItemId": row["b_capture_item_id"],
        "parentDocumentId": row["b_parent_document_id"],
        "matchingPolicyVersion": row["b_matching_policy_version"],
        "termPolicyVersion": row["b_term_policy_version"],
    }
    row["b_binding_id"] = "acadauthbind_" + canonical_sha256(natural)[:32]
    row["b_binding_fingerprint_sha256"] = canonical_sha256(_binding_payload(row))


def _refresh_link(row):
    nested = {
        "bindingFingerprintSha256": row["b_binding_fingerprint_sha256"],
        "captureRecordFingerprintSha256": row["ci_record_fingerprint"],
        "sourceRecord": row["ci_source_record"],
    }
    row["l_evidence"] = {
        "bindingId": row["b_binding_id"],
        "bindingFingerprintSha256": row["b_binding_fingerprint_sha256"],
        "captureItemId": row["b_capture_item_id"],
        "sourceIdentityKey": row["l_source_identity_key"],
        "observedSourceUrl": row["ci_source_url"],
        "representativeUrl": row["b_representative_url"],
        "sourcePublicationStatus": row["b_source_publication_status"],
        "evidence": nested,
    }
    row["l_link_fingerprint_sha256"] = canonical_sha256(row["l_evidence"])


def _refresh_receipt(row):
    row["r_receipt_id"] = (
        "acadactrcpt_"
        + canonical_sha256({"bindingId": row["b_binding_id"]})[:32]
    )
    row["r_binding_id"] = row["b_binding_id"]
    row["r_receipt_payload"] = {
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
    row["r_receipt_fingerprint_sha256"] = canonical_sha256(
        row["r_receipt_payload"]
    )


def make_row(
    *,
    capture_nibble: str = "4",
    link_nibble: str = "5",
    scope: str = "chuncheon_samcheok",
    board: str = "714",
    pst_sn: str = "991",
    bundle: str = "fall_winter",
    primary_term: str = "fall",
    activation_status: str = "created",
    direct_binding_id: str | None = None,
    direct_source_link_id: str | None = None,
    source_publication_status: str = "published_official_url",
    direct_source_publication_status: str | None = None,
):
    capture_item_id = "accliveitem_" + capture_nibble * 32
    source_link_id = "evsrc_" + link_nibble * 32
    detail_url = (
        f"https://www.kangwon.ac.kr/ko/bbs/{board}/detail.do?pstSn={pst_sn}"
    )
    source_url = (
        f"https://www.kangwon.ac.kr/ko/bbs/{board}/list.do"
        if source_publication_status == "published_safe_list_fallback"
        else detail_url
    )
    source_record = {
        "pstSn": pst_sn,
        "ttl": "2학기 수강신청",
        "etc1Cn": "2026-08-12",
        "etc3Cn": "2026-08-14",
    }
    capture_evidence = {
        "captureItemIdentity": capture_item_id,
        "institutionId": "kangwon.ac.kr",
        "boardId": board,
        "pstSn": pst_sn,
        "academicScopeId": scope,
        "sourceUrl": source_url,
    }
    row = {
        "r_receipt_id": None,
        "r_binding_id": None,
        "r_event_identity_key": None,
        "r_calendar_event_id": EVENT_ID,
        "r_source_link_id": source_link_id,
        "r_active_revision_id": REVISION_ID,
        "r_head_generation": 1,
        "r_activation_status": activation_status,
        "r_projection_fingerprint_sha256": None,
        "r_receipt_payload": None,
        "r_receipt_fingerprint_sha256": None,
        "i_event_identity_key": None,
        "i_calendar_event_id": EVENT_ID,
        "i_institution_id": "kangwon.ac.kr",
        "i_academic_year": 2026,
        "i_parent_row_id": PARENT_ROW_ID,
        "i_academic_scope_id": scope,
        "i_identity_payload": None,
        "i_identity_fingerprint_sha256": None,
        "b_binding_id": None,
        "b_capture_item_id": capture_item_id,
        "b_parent_document_id": PARENT_DOCUMENT_ID,
        "b_parent_row_id": PARENT_ROW_ID,
        "b_resolution_status": "exact_match",
        "b_academic_year": 2026,
        "b_academic_scope_id": scope,
        "b_primary_term": primary_term,
        "b_occurrence_term": None,
        "b_occurrence_season": None,
        "b_term_memberships": [primary_term],
        "b_subscription_bundle": bundle,
        "b_operational_title": "2학기 수강신청",
        "b_operational_start": "2026-08-12",
        "b_operational_end": "2026-08-14",
        "b_resolution_review_state": "auto_confirmed",
        "b_auto_activation_eligible": True,
        "b_source_publication_status": source_publication_status,
        "b_representative_url": source_url,
        "b_matching_policy_version": "noticepilot.academicParentMatching.v0.1",
        "b_term_policy_version": "noticepilot.academicTermBundlePolicy.v0.1",
        "b_warning_codes": [],
        "b_evidence": {
            "captureItem": capture_evidence,
            "parentDocument": {
                "parentDocumentId": PARENT_DOCUMENT_ID,
                "academicYear": 2026,
            },
            "parentRow": {"parentRowId": PARENT_ROW_ID},
            "termBundle": {
                "termMemberships": [primary_term],
                "subscriptionBundle": bundle,
            },
        },
        "b_binding_fingerprint_sha256": None,
        "ci_capture_item_id": capture_item_id,
        "ci_pst_sn": pst_sn,
        "ci_source_url": source_url,
        "ci_source_record": source_record,
        "ci_record_fingerprint": canonical_sha256(source_record),
        "c_institution_id": "kangwon.ac.kr",
        "c_board_id": board,
        "c_academic_scope_id": scope,
        "l_source_link_id": source_link_id,
        "l_binding_id": None,
        "l_event_identity_key": None,
        "l_calendar_event_id": EVENT_ID,
        "l_capture_item_id": capture_item_id,
        "l_source_identity_key": f"kangwon.ac.kr:{board}:{pst_sn}",
        "l_observed_source_url": source_url,
        "l_representative_url": source_url,
        "l_source_publication_status": source_publication_status,
        "l_evidence": None,
        "l_link_fingerprint_sha256": None,
        "h_calendar_event_id": EVENT_ID,
        "h_active_revision_id": REVISION_ID,
        "h_head_generation": 1,
        "ra_revision_id": REVISION_ID,
        "ra_calendar_event_id": EVENT_ID,
        "ra_head_generation": 1,
        "ra_event_payload": None,
        "ra_revision_payload": None,
        "ra_authority_payload": None,
        "ra_event_digest_valid": True,
        "ra_revision_digest_valid": True,
        "ra_authority_digest_valid": True,
        "a_revision_id": REVISION_ID,
        "a_calendar_event_id": EVENT_ID,
        "a_head_generation": 1,
        "a_event_payload": None,
        "a_revision_payload": None,
        "a_authority_payload": None,
        "a_event_digest_valid": True,
        "a_revision_digest_valid": True,
        "a_authority_digest_valid": True,
    }
    _refresh_binding(row)
    identity_payload = {
        "institutionId": "kangwon.ac.kr",
        "academicYear": 2026,
        "parentRowId": PARENT_ROW_ID,
        "academicScopeId": scope,
    }
    identity_key = canonical_sha256(identity_payload)
    row["i_event_identity_key"] = identity_key
    row["i_identity_payload"] = identity_payload
    row["i_identity_fingerprint_sha256"] = identity_key
    row["r_event_identity_key"] = identity_key
    row["l_event_identity_key"] = identity_key
    row["l_binding_id"] = row["b_binding_id"]
    _refresh_link(row)

    direct_binding = direct_binding_id or row["b_binding_id"]
    direct_link = direct_source_link_id or (
        source_link_id if direct_binding == row["b_binding_id"] else "evsrc_" + "9" * 32
    )
    direct_publication = (
        direct_source_publication_status or source_publication_status
    )
    projection = {
        "title": row["b_operational_title"],
        "startDate": row["b_operational_start"],
        "endDate": row["b_operational_end"],
        "academicYear": row["b_academic_year"],
        "academicScopeId": row["b_academic_scope_id"],
        "primaryTerm": row["b_primary_term"],
        "subscriptionBundle": row["b_subscription_bundle"],
    }
    event = {
        "schemaVersion": "noticepilot.calendarEventRegistryEvent.v0.1",
        "calendarEventId": EVENT_ID,
        "idStrategy": "registry_assigned_opaque_v0",
        "registryId": "academic-authority-qrs-v0.1",
        "canonicalCandidateId": direct_binding,
        "canonicalSourceNoticeId": "knu-714-991",
        "sourceCandidateIds": [direct_binding],
        "sourceNoticeIds": ["knu-714-991"],
        "relationBasis": "singleton",
        "projection": projection,
        "status": "published",
        "revisionNumber": 1,
        "sequence": 0,
        "activeRevisionId": REVISION_ID,
        "version": 1,
        "createdAt": "2026-07-29T00:00:00Z",
        "updatedAt": "2026-07-29T00:00:00Z",
        "icsUidMigrationPerformed": False,
    }
    revision = {
        "schemaVersion": "noticepilot.calendarEventRevision.v0.1",
        "revisionId": REVISION_ID,
        "calendarEventId": EVENT_ID,
        "revisionNumber": 1,
        "sequence": 0,
        "kind": "created",
        "sourceCandidateId": direct_binding,
        "previousRevisionId": None,
        "projection": projection,
        "active": True,
        "recordedAt": "2026-07-29T00:00:00Z",
        "evidencePairIds": [],
    }
    authority = {
        "schemaVersion": "noticepilot.academicCalendarRevisionAuthority.v0.1",
        "calendarEventId": EVENT_ID,
        "calendarEventRevisionId": REVISION_ID,
        "reconciliationDomain": "official_academic_calendar",
        "academicCalendarScopeId": scope,
        "reviewState": "auto_confirmed",
        "hasValidNormalizedDate": True,
        "hasAuthoritativeOperationalDate": True,
        "representativeSourceLinkId": direct_link,
        "representativeSourcePublicationStatus": direct_publication,
    }
    row["ra_event_payload"] = event
    row["ra_revision_payload"] = revision
    row["ra_authority_payload"] = authority
    row["a_event_payload"] = deepcopy(event)
    row["a_revision_payload"] = deepcopy(revision)
    row["a_authority_payload"] = deepcopy(authority)
    row["r_projection_fingerprint_sha256"] = canonical_sha256(projection)
    _refresh_receipt(row)
    return row


def load(rows, feed=Feed()):
    connection = _Connection(rows)
    result = load_qrs_direct_feed_records(
        database_url="postgresql://unused",
        resolved_feed=feed,
        connection_factory=lambda: connection,
    )
    return result, connection


class QrsDirectFeedPublicContractTests(unittest.TestCase):
    def test_query_is_scoped_by_subscription_before_fetchall(self):
        feed = Feed(
            academic_scope_ids=("chuncheon_samcheok", "gangneung_wonju"),
            subscription_bundles=("spring_summer", "fall_winter"),
        )

        records, connection = load([], feed)

        self.assertEqual(records, ())
        query, parameters = connection.cursor_value.executions[-1]
        normalized_query = " ".join(query.split())
        self.assertTrue(
            "b.academic_scope_id = ANY(%s)" in normalized_query,
            "QRS query must filter academic scopes before fetchall",
        )
        self.assertTrue(
            "b.subscription_bundle = ANY(%s)" in normalized_query,
            "QRS query must filter subscription bundles before fetchall",
        )
        self.assertEqual(
            parameters,
            (
                ["chuncheon_samcheok", "gangneung_wonju"],
                ["both", "spring_summer", "fall_winter"],
            ),
        )
        self.assertTrue(connection.closed)

    def test_read_model_module_exists(self) -> None:
        self.assertTrue(
            (ROOT / "noticepilot_qrs_direct_feed.py").is_file(),
            "AB-2 must provide the QRS direct-feed read model",
        )

    def test_missing_receipt_returns_zero_records_in_read_only_transaction(self):
        records, connection = load([])
        self.assertEqual(records, ())
        statements = "\n".join(connection.cursor_value.statements)
        self.assertIn("SET TRANSACTION READ ONLY", statements)
        self.assertIn("academic_authority_activation_receipt AS r", statements)
        self.assertIn("LEFT JOIN", statements)
        self.assertTrue(connection.closed)

    def test_one_direct_receipt_returns_exact_all_day_merge_record(self):
        row = make_row()
        records, _ = load([row])
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertIsInstance(record, DirectFeedMergeRecord)
        self.assertEqual(record.active_revision_id, REVISION_ID)
        self.assertEqual(record.academic_scope_id, "chuncheon_samcheok")
        self.assertEqual(record.subscription_bundle, "fall_winter")
        self.assertEqual(
            record.projection_fingerprint_sha256,
            row["r_projection_fingerprint_sha256"],
        )
        self.assertEqual(record.event.calendar_event_id, EVENT_ID)
        self.assertEqual(record.event.sequence, 0)
        self.assertEqual(record.event.summary, "2학기 수강신청")
        self.assertEqual(record.event.description, f"출처: {SOURCE_URL}")
        self.assertTrue(record.event.all_day)
        self.assertEqual(record.event.start_date, "2026-08-12")
        self.assertEqual(record.event.end_date, "2026-08-14")
        self.assertIsNone(record.event.start_at)
        self.assertIsNone(record.event.end_at)

    def test_structural_receipt_and_joined_chain_corruption_fail_closed(self):
        mutations = (
            ("r_receipt_id", "bad"),
            ("i_event_identity_key", None),
            ("b_binding_id", None),
            ("l_source_link_id", None),
            ("ci_capture_item_id", None),
            ("h_calendar_event_id", None),
            ("a_revision_id", None),
            ("ra_revision_id", None),
        )
        for key, value in mutations:
            with self.subTest(key=key):
                row = make_row()
                row[key] = value
                with self.assertRaisesRegex(
                    QrsDirectFeedIntegrityError,
                    "^QRS direct-feed storage integrity failed$",
                ):
                    load([row])

    def test_receipt_identity_source_link_and_activation_fingerprints_are_checked(self):
        mutations = (
            "r_receipt_fingerprint_sha256",
            "i_identity_fingerprint_sha256",
            "b_binding_fingerprint_sha256",
            "l_link_fingerprint_sha256",
        )
        for key in mutations:
            with self.subTest(key=key):
                row = make_row()
                row[key] = "f" * 64
                with self.assertRaises(QrsDirectFeedIntegrityError):
                    load([row])
        for key in (
            "ra_event_digest_valid",
            "ra_revision_digest_valid",
            "ra_authority_digest_valid",
            "a_event_digest_valid",
            "a_revision_digest_valid",
            "a_authority_digest_valid",
        ):
            with self.subTest(key=key):
                row = make_row()
                row[key] = False
                with self.assertRaises(QrsDirectFeedIntegrityError):
                    load([row])

    def test_source_link_nested_evidence_uses_capture_source_record(self):
        row = make_row()
        row["l_evidence"]["evidence"]["sourceRecord"]["ttl"] = "forged"
        row["l_link_fingerprint_sha256"] = canonical_sha256(row["l_evidence"])
        with self.assertRaises(QrsDirectFeedIntegrityError):
            load([row])

    def test_malformed_stored_json_is_redacted_integrity_not_availability(self):
        row = make_row()
        row["r_receipt_payload"] = "{not-json"
        with self.assertRaisesRegex(
            QrsDirectFeedIntegrityError,
            "^QRS direct-feed storage integrity failed$",
        ) as raised:
            load([row])
        self.assertIsNone(raised.exception.__cause__)

    def test_activation_cross_field_relations_are_validated(self):
        mutations = ("authority_scope", "authority_publication", "sequence")
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                row = make_row()
                if mutation == "authority_scope":
                    row["ra_authority_payload"][
                        "academicCalendarScopeId"
                    ] = "gangneung_wonju"
                    row["a_authority_payload"][
                        "academicCalendarScopeId"
                    ] = "gangneung_wonju"
                elif mutation == "authority_publication":
                    row["ra_authority_payload"][
                        "representativeSourcePublicationStatus"
                    ] = "published_safe_list_fallback"
                    row["a_authority_payload"][
                        "representativeSourcePublicationStatus"
                    ] = "published_safe_list_fallback"
                else:
                    row["ra_event_payload"]["sequence"] = 7
                    row["a_event_payload"]["sequence"] = 7
                with self.assertRaises(QrsDirectFeedIntegrityError):
                    load([row])

    def test_unknown_binding_state_is_integrity_not_publication_exclusion(self):
        row = make_row()
        row["b_resolution_status"] = "invented"
        _refresh_binding(row)
        row["l_binding_id"] = row["b_binding_id"]
        _refresh_link(row)
        _refresh_receipt(row)
        with self.assertRaises(QrsDirectFeedIntegrityError):
            load([row])

    def test_generation_mismatch_fails_before_classification(self):
        for key in ("r_head_generation", "ra_head_generation", "h_head_generation"):
            with self.subTest(key=key):
                row = make_row()
                row[key] = 2
                if key == "r_head_generation":
                    _refresh_receipt(row)
                with self.assertRaises(QrsDirectFeedIntegrityError):
                    load([row])

    def test_valid_historical_receipt_returns_zero_records(self):
        row = make_row()
        row["h_active_revision_id"] = "evrev_" + "8" * 32
        row["h_head_generation"] = 2
        row["a_revision_id"] = row["h_active_revision_id"]
        row["a_head_generation"] = 2
        row["a_event_payload"]["activeRevisionId"] = row["h_active_revision_id"]
        row["a_event_payload"]["revisionNumber"] = 2
        row["a_event_payload"]["version"] = 2
        row["a_event_payload"]["sequence"] = 1
        row["a_revision_payload"]["revisionId"] = row["h_active_revision_id"]
        row["a_revision_payload"]["revisionNumber"] = 2
        row["a_revision_payload"]["sequence"] = 1
        row["a_revision_payload"]["kind"] = "extension"
        row["a_revision_payload"]["previousRevisionId"] = REVISION_ID
        row["a_authority_payload"]["calendarEventRevisionId"] = row[
            "h_active_revision_id"
        ]
        records, _ = load([row])
        self.assertEqual(records, ())

    def test_created_activated_and_reused_status_semantics_are_enforced(self):
        created = make_row()
        created["ra_revision_payload"]["kind"] = "extension"
        created["a_revision_payload"]["kind"] = "extension"
        with self.assertRaises(QrsDirectFeedIntegrityError):
            load([created])

        activated = make_row(activation_status="activated")
        _refresh_receipt(activated)
        activated["ra_revision_payload"]["kind"] = "created"
        activated["a_revision_payload"]["kind"] = "created"
        with self.assertRaises(QrsDirectFeedIntegrityError):
            load([activated])

        reused = make_row(activation_status="reused")
        _refresh_receipt(reused)
        with self.assertRaises(QrsDirectFeedIntegrityError):
            load([reused])

    def test_direct_plus_reused_emits_once_and_reused_only_emits_zero(self):
        direct = make_row()
        reused = make_row(
            capture_nibble="6",
            link_nibble="7",
            activation_status="reused",
            direct_binding_id=direct["b_binding_id"],
        )
        records, _ = load([direct, reused])
        self.assertEqual(len(records), 1)

        reused_records, _ = load([reused])
        self.assertEqual(reused_records, ())

    def test_reused_receipt_allows_direct_source_publication_difference(self):
        for direct_status, reused_status in (
            ("published_official_url", "published_safe_list_fallback"),
            ("published_safe_list_fallback", "published_official_url"),
        ):
            with self.subTest(
                direct_status=direct_status,
                reused_status=reused_status,
            ):
                direct = make_row(
                    source_publication_status=direct_status,
                )
                reused = make_row(
                    capture_nibble="6",
                    link_nibble="7",
                    activation_status="reused",
                    direct_binding_id=direct["b_binding_id"],
                    direct_source_link_id=direct["l_source_link_id"],
                    source_publication_status=reused_status,
                    direct_source_publication_status=direct_status,
                )
                records, _ = load([direct, reused])
                self.assertEqual(len(records), 1)
                self.assertEqual(
                    records[0].event.canonical_source_url,
                    direct["b_representative_url"],
                )

    def test_two_direct_rows_are_integrity_error(self):
        direct = make_row()
        with self.assertRaises(QrsDirectFeedIntegrityError):
            load([direct, deepcopy(direct)])

    def test_requires_review_valid_returns_zero_but_corrupted_fails(self):
        row = make_row()
        row["b_resolution_status"] = "live_correction_match"
        row["b_resolution_review_state"] = "requires_review"
        row["b_auto_activation_eligible"] = False
        _refresh_binding(row)
        row["l_binding_id"] = row["b_binding_id"]
        _refresh_link(row)
        _refresh_receipt(row)
        records, _ = load([row])
        self.assertEqual(records, ())

        row["r_receipt_fingerprint_sha256"] = "f" * 64
        with self.assertRaises(QrsDirectFeedIntegrityError):
            load([row])

    def test_projection_requires_exact_seven_keys_and_binding_equality(self):
        for mutation in ("extra", "scope"):
            with self.subTest(mutation=mutation):
                row = make_row()
                if mutation == "extra":
                    row["ra_event_payload"]["projection"]["extra"] = True
                    row["ra_revision_payload"]["projection"]["extra"] = True
                    row["a_event_payload"]["projection"]["extra"] = True
                    row["a_revision_payload"]["projection"]["extra"] = True
                else:
                    row["ra_event_payload"]["projection"][
                        "academicScopeId"
                    ] = "gangneung_wonju"
                    row["ra_revision_payload"]["projection"][
                        "academicScopeId"
                    ] = "gangneung_wonju"
                    row["a_event_payload"]["projection"][
                        "academicScopeId"
                    ] = "gangneung_wonju"
                    row["a_revision_payload"]["projection"][
                        "academicScopeId"
                    ] = "gangneung_wonju"
                row["r_projection_fingerprint_sha256"] = canonical_sha256(
                    row["ra_event_payload"]["projection"]
                )
                _refresh_receipt(row)
                with self.assertRaises(QrsDirectFeedIntegrityError):
                    load([row])

    def test_scope_bundle_both_cutoff_status_and_eligibility_filters(self):
        cases = []
        cases.append((make_row(), Feed(academic_scope_ids=("gangneung_wonju",))))
        cases.append((make_row(), Feed(subscription_bundles=("spring_summer",))))

        both = make_row(bundle="both")
        _refresh_binding(both)
        both["l_binding_id"] = both["b_binding_id"]
        _refresh_link(both)
        projection = both["ra_event_payload"]["projection"]
        projection["subscriptionBundle"] = "both"
        both["a_event_payload"]["projection"]["subscriptionBundle"] = "both"
        both["ra_revision_payload"]["projection"]["subscriptionBundle"] = "both"
        both["a_revision_payload"]["projection"]["subscriptionBundle"] = "both"
        both["r_projection_fingerprint_sha256"] = canonical_sha256(projection)
        _refresh_receipt(both)
        included, _ = load(
            [both], Feed(subscription_bundles=("spring_summer",))
        )
        self.assertEqual(len(included), 1)

        cutoff = make_row()
        cases.append(
            (cutoff, Feed(subscribed_at="2026-08-15T00:00:00+09:00"))
        )
        cancelled = make_row()
        cancelled["ra_event_payload"]["status"] = "cancelled"
        cancelled["a_event_payload"]["status"] = "cancelled"
        cases.append((cancelled, Feed()))
        ineligible = make_row()
        ineligible["ra_authority_payload"]["reviewState"] = "requires_review"
        ineligible["a_authority_payload"]["reviewState"] = "requires_review"
        cases.append((ineligible, Feed()))
        for row, feed in cases:
            with self.subTest(feed=feed, status=row["ra_event_payload"]["status"]):
                records, _ = load([row], feed)
                self.assertEqual(records, ())

    def test_invalid_resolved_feed_is_rejected_before_connecting(self):
        invalid = (
            Feed(academic_scope_ids=()),
            Feed(academic_scope_ids=("gangneung_wonju", "chuncheon_samcheok")),
            Feed(subscription_bundles=()),
            Feed(subscription_bundles=("fall_winter", "spring_summer")),
            Feed(subscribed_at="2026-07-27T00:00:00"),
        )
        for feed in invalid:
            with self.subTest(feed=feed):
                called = False

                def connect():
                    nonlocal called
                    called = True
                    return _Connection([])

                with self.assertRaises(QrsDirectFeedIntegrityError):
                    load_qrs_direct_feed_records(
                        database_url="unused",
                        resolved_feed=feed,
                        connection_factory=connect,
                    )
                self.assertFalse(called)

    def test_connection_errors_are_redacted_without_cause(self):
        secret = "host password port raw-row"

        def connect():
            raise RuntimeError(secret)

        with self.assertRaisesRegex(
            QrsDirectFeedUnavailableError,
            "^QRS direct-feed database is unavailable$",
        ) as raised:
            load_qrs_direct_feed_records(
                database_url=secret,
                resolved_feed=Feed(),
                connection_factory=connect,
            )
        self.assertNotIn(secret, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)


if __name__ == "__main__":
    unittest.main()
