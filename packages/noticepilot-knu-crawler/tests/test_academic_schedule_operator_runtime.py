from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from noticepilot_academic_authority_activation_adapter import (
    AcademicAuthorityActivationResult,
)
from noticepilot_academic_parent_schedule import load_academic_parent_schedule
from noticepilot_academic_term_bundle_policy import load_academic_term_bundle_policy
from noticepilot_postgres_direct_feed import RenderedDirectFeed, ResolvedDirectFeed
from noticepilot_postgres_persistence import canonical_sha256
from persistence.academic_live_source_store import (
    AcademicLiveSourceCaptureResult,
    validate_academic_live_source_capture_request,
)
from persistence.academic_parent_authority_store import (
    AcademicAuthorityBindingResult,
    PersistedAcademicLiveSourceCaptureItem,
    normalize_academic_authority_binding,
)

from noticepilot_academic_schedule_operator_runtime import (
    AcademicScheduleBoardProcessor,
    count_active_academic_feeds,
    render_academic_feed_snapshot,
)


ROOT = Path(__file__).resolve().parents[1]
PARENT_SCHEDULE = load_academic_parent_schedule(
    ROOT / "configs/academic_parent_schedules/knu_2026_academic_calendar.v0.1.json"
)
TERM_POLICY = load_academic_term_bundle_policy(
    ROOT / "configs/academic_term_bundle_policy.v0.1.json"
)


def schedule_html(*rows: dict[str, object]) -> bytes:
    return (
        "<script>"
        + "".join(
            "scheduleData.push(" + json.dumps(row, ensure_ascii=False) + ");"
            for row in rows
        )
        + "</script>"
    ).encode("utf-8")


def source_row(
    *,
    pst_sn: str = "714101",
    title: str = "1학기 개강",
    start: str = "2026-03-03",
    end: str | None = None,
) -> dict[str, object]:
    return {
        "pstSn": pst_sn,
        "ttl": title,
        "etc1Cn": start,
        "etc2Cn": "00:00",
        "etc3Cn": end or start,
        "etc4Cn": "00:00",
    }


class FakeLiveSourceStore:
    """In-memory implementation of the immutable capture-store contract."""

    def __init__(self) -> None:
        self.requests = []
        self.items_by_capture_row: dict[str, tuple[PersistedAcademicLiveSourceCaptureItem, ...]] = {}
        self._fingerprints: dict[str, str] = {}

    def persist(self, request):
        normalized = validate_academic_live_source_capture_request(request)
        self.requests.append(request)
        prior_fingerprint = self._fingerprints.get(normalized.capture_row_id)
        if prior_fingerprint is None:
            self._fingerprints[normalized.capture_row_id] = normalized.capture_fingerprint
            self.items_by_capture_row[normalized.capture_row_id] = tuple(
                PersistedAcademicLiveSourceCaptureItem(
                    capture_item_id=str(item["captureItemId"]),
                    capture_row_id=normalized.capture_row_id,
                    institution_id=normalized.request.institution_id,
                    board_id=normalized.request.board_id,
                    academic_scope_id=normalized.request.academic_scope_id,
                    pst_sn=str(item["pstSn"]),
                    source_url=str(item["sourceUrl"]),
                    source_ordinal=int(item["sourceOrdinal"]),
                    source_record=dict(item["sourceRecord"]),
                    record_fingerprint=str(item["recordFingerprint"]),
                )
                for item in normalized.items
            )
            status = "committed"
        else:
            if prior_fingerprint != normalized.capture_fingerprint:
                raise AssertionError("capture identity must be immutable")
            status = "already_applied"
        return AcademicLiveSourceCaptureResult(
            status=status,
            capture_row_id=normalized.capture_row_id,
            capture_id=normalized.request.capture_id,
            item_count=len(normalized.items),
            body_sha256=normalized.body_sha256,
            capture_fingerprint=normalized.capture_fingerprint,
        )


class FakeParentAuthorityStore:
    """Persists only resolution bindings; it deliberately exposes no event API."""

    def __init__(self, live_store: FakeLiveSourceStore) -> None:
        self.live_store = live_store
        self.binding_requests = []
        self.binding_resolutions = {}
        self._bindings = {}

    def read_capture_items(self, capture_row_id: str):
        return self.live_store.items_by_capture_row[capture_row_id]

    def persist_binding(self, request):
        self.binding_requests.append(request)
        normalized = normalize_academic_authority_binding(request)
        binding_id = normalized.binding_id
        status = "already_applied" if binding_id in self._bindings else "committed"
        result = AcademicAuthorityBindingResult(
            status=status,
            binding_id=binding_id,
            capture_item_id=normalized.capture_item_id,
            parent_document_id=normalized.parent_document_id,
            binding_fingerprint_sha256=normalized.binding_fingerprint_sha256,
        )
        self._bindings[binding_id] = result
        self.binding_resolutions[binding_id] = request.resolution
        return result


class FakeActivationAdapter:
    """Models only the binding-ID activation boundary and stable event identity."""

    def __init__(self, parent_store: FakeParentAuthorityStore) -> None:
        self.parent_store = parent_store
        self.calls: list[str] = []
        self.results_by_binding = {}
        self.events_by_parent_row = {}

    def activate(self, binding_id: str):
        if not isinstance(binding_id, str) or not binding_id.startswith("acadauthbind_"):
            raise AssertionError("activation must receive a persisted binding ID")
        self.calls.append(binding_id)
        if binding_id in self.results_by_binding:
            previous = self.results_by_binding[binding_id]
            return AcademicAuthorityActivationResult(
                status="already_applied",
                binding_id=previous.binding_id,
                calendar_event_id=previous.calendar_event_id,
                active_revision_id=previous.active_revision_id,
                head_generation=previous.head_generation,
            )
        resolution = self.parent_store.binding_resolutions[binding_id]
        identity_key = (
            resolution.parent_row_id,
            resolution.academic_scope_id,
            resolution.academic_year,
        )
        event_id = self.events_by_parent_row.get(identity_key)
        status = "reused" if event_id is not None else "created"
        if event_id is None:
            event_id = "evt_" + canonical_sha256({"identity": identity_key})[:32]
            self.events_by_parent_row[identity_key] = event_id
        result = AcademicAuthorityActivationResult(
            status=status,
            binding_id=binding_id,
            calendar_event_id=event_id,
            active_revision_id="evrev_" + "1" * 32,
            head_generation=1,
        )
        self.results_by_binding[binding_id] = result
        return result


class _Cursor:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, _values=None) -> None:
        self.statements.append(statement)

    def fetchone(self):
        return (2,)


class _Connection:
    def __init__(self) -> None:
        self.cursor_value = _Cursor()
        self.closed = False

    def transaction(self):
        return nullcontext()

    def cursor(self):
        return self.cursor_value

    def close(self) -> None:
        self.closed = True


class AcademicAnnualNetworkClientTests(unittest.TestCase):
    def test_fetch_accepts_the_exact_annual_search_year_list_url(self) -> None:
        operator_path = (
            ROOT.parents[1] / "server/python/academic_schedule_operator.py"
        )
        specification = importlib.util.spec_from_file_location(
            "academic_schedule_operator_annual_network_test",
            operator_path,
        )
        self.assertIsNotNone(specification)
        self.assertIsNotNone(specification.loader)
        operator = importlib.util.module_from_spec(specification)
        sys.modules[specification.name] = operator
        specification.loader.exec_module(operator)
        requested_url = (
            "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026"
        )
        transport_calls = []

        def transport(url, _hostname, _address, _target):
            transport_calls.append(url)
            return operator.HttpResponse(
                200,
                {"Content-Type": "text/html; charset=utf-8"},
                b"<script></script>",
            )

        client = operator.AcademicAnnualNetworkClient(
            source=operator.SOURCES[0],
            year=2026,
            resolver=lambda _host: ["8.8.8.8"],
            transport=transport,
            sleep=lambda _seconds: None,
        )

        try:
            result = client.fetch(requested_url, "list")
        except operator.IngestionError as error:
            self.fail(f"exact annual list URL was rejected: {error.code}")

        self.assertEqual(
            result, (b"<script></script>", "text/html; charset=utf-8")
        )
        self.assertEqual(transport_calls, [requested_url])


class AcademicScheduleBoardProcessorTests(unittest.TestCase):
    def make_processor(self):
        live_store = FakeLiveSourceStore()
        parent_store = FakeParentAuthorityStore(live_store)
        activation_adapter = FakeActivationAdapter(parent_store)
        return (
            AcademicScheduleBoardProcessor(
                live_store=live_store,
                parent_store=parent_store,
                activation_adapter=activation_adapter,
                parent_schedule=PARENT_SCHEDULE,
                term_policy=TERM_POLICY,
            ),
            live_store,
            parent_store,
            activation_adapter,
        )

    def process(self, processor, *, board_id="714", body=None, fetched_at="2026-07-29T00:00:00Z"):
        return processor.process_board(
            board_id=board_id,
            year=2026,
            requested_url=(
                f"https://www.kangwon.ac.kr/ko/bbs/{board_id}/list.do?searchYear=2026"
            ),
            body_bytes=body or schedule_html(source_row()),
            content_type="text/html; charset=utf-8",
            fetched_at=fetched_at,
        )

    def test_exact_714_persists_capture_and_binding_then_activates_by_binding_id(self) -> None:
        processor, live_store, parent_store, activation_adapter = self.make_processor()

        result = self.process(processor)

        self.assertEqual(result.capture_status, "committed")
        self.assertEqual(
            (result.fetched, result.normalized, result.bound, result.activated, result.review_only, result.skipped),
            (1, 1, 1, 1, 0, 0),
        )
        self.assertEqual(result.activation_statuses, ("created",))
        self.assertEqual(live_store.requests[0].academic_scope_id, "chuncheon_samcheok")
        self.assertEqual(parent_store.binding_requests[0].resolution.status, "exact_match")
        self.assertEqual(
            activation_adapter.calls,
            [next(iter(parent_store.binding_resolutions))],
        )

    def test_unresolved_row_persists_review_binding_without_activation(self) -> None:
        processor, _live_store, parent_store, activation_adapter = self.make_processor()

        result = self.process(
            processor,
            body=schedule_html(source_row(title="미확인 학사 일정", start="2026-04-17")),
        )

        self.assertEqual(result.capture_status, "committed")
        self.assertEqual((result.bound, result.activated, result.review_only), (1, 0, 1))
        self.assertEqual(result.activation_statuses, ())
        self.assertEqual(parent_store.binding_requests[0].resolution.status, "unresolved")
        self.assertFalse(parent_store.binding_requests[0].resolution.auto_activation_eligible)
        self.assertEqual(
            parent_store.binding_requests[0].parent_document_id,
            PARENT_SCHEDULE["parentDocument"]["parentDocumentId"],
        )
        self.assertEqual(activation_adapter.calls, [])

    def test_exact_replay_reuses_the_same_capture_and_activation_receipt(self) -> None:
        processor, live_store, _parent_store, activation_adapter = self.make_processor()
        body = schedule_html(source_row())

        first = self.process(processor, body=body)
        replay = self.process(processor, body=body)

        self.assertEqual(first.capture_status, "committed")
        self.assertEqual(replay.capture_status, "already_applied")
        self.assertEqual(live_store.requests[0].capture_id, live_store.requests[1].capture_id)
        self.assertEqual(len(live_store.items_by_capture_row), 1)
        self.assertEqual(replay.activation_statuses, ("already_applied",))
        self.assertEqual(replay.unchanged, 1)
        self.assertEqual(len(activation_adapter.events_by_parent_row), 1)

    def test_later_observation_reuses_event_identity_without_reusing_capture_identity(self) -> None:
        processor, live_store, _parent_store, activation_adapter = self.make_processor()
        body = schedule_html(source_row())

        first = self.process(processor, body=body, fetched_at="2026-07-29T00:00:00Z")
        later = self.process(processor, body=body, fetched_at="2026-07-30T00:00:00Z")

        self.assertEqual(first.activation_statuses, ("created",))
        self.assertEqual(later.capture_status, "committed")
        self.assertEqual(later.activation_statuses, ("reused",))
        self.assertEqual(later.unchanged, 1)
        self.assertNotEqual(live_store.requests[0].capture_id, live_store.requests[1].capture_id)
        self.assertEqual(len(live_store.items_by_capture_row), 2)
        self.assertEqual(len(activation_adapter.events_by_parent_row), 1)

    def test_parser_failures_are_skipped_before_capture_items_are_persisted(self) -> None:
        processor, live_store, _parent_store, _activation_adapter = self.make_processor()
        body = schedule_html(
            source_row(pst_sn="714101"),
            source_row(pst_sn="714102", title="invalid", start="2026-05-03", end="2026-05-01"),
        )

        result = self.process(processor, body=body)

        self.assertEqual((result.fetched, result.normalized, result.skipped), (1, 1, 1))
        self.assertEqual(live_store.requests[0].source_items[0].pst_sn, "714101")
        self.assertEqual(len(live_store.requests[0].source_items), 1)

    def test_real_processor_result_maps_one_annual_fetch_into_operator_report(self) -> None:
        processor, _live_store, _parent_store, _activation_adapter = self.make_processor()
        operator_path = (
            ROOT.parents[1] / "server/python/academic_schedule_operator.py"
        )
        specification = importlib.util.spec_from_file_location(
            "academic_schedule_operator_runtime_mapping_test",
            operator_path,
        )
        self.assertIsNotNone(specification)
        self.assertIsNotNone(specification.loader)
        operator = importlib.util.module_from_spec(specification)
        sys.modules[specification.name] = operator
        specification.loader.exec_module(operator)

        body = schedule_html(
            source_row(pst_sn="714101"),
            source_row(
                pst_sn="714102",
                title="invalid",
                start="2026-05-03",
                end="2026-05-01",
            ),
        )

        def transport(url, _hostname, _address, _target):
            if url == "https://www.kangwon.ac.kr/robots.txt":
                return operator.HttpResponse(
                    200,
                    {"Content-Type": "text/plain; charset=utf-8"},
                    b"User-agent: *\nAllow: /ko/bbs/\n",
                )
            return operator.HttpResponse(
                200,
                {"Content-Type": "text/html; charset=utf-8"},
                body,
            )

        factory_calls = []

        class ProcessorFactory:
            @classmethod
            def from_database_url(cls, database_url):
                factory_calls.append(database_url)
                return processor

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(
                    operator,
                    "AcademicScheduleBoardProcessor",
                    ProcessorFactory,
                ),
                patch.object(
                    operator,
                    "count_active_academic_feeds",
                    return_value=0,
                ),
            ):
                result = operator.run_operator(
                    year=2026,
                    state_root=str(Path(directory) / "state"),
                    confirm_live=True,
                    database_url="postgresql://operator-test",
                    resolver=lambda _host: ["8.8.8.8"],
                    transport=transport,
                    sleep=lambda _seconds: None,
                    now=lambda: "2026-07-29T00:00:00+00:00",
                )
            report = json.loads(Path(result.report_path).read_text())

        self.assertEqual(factory_calls, ["postgresql://operator-test"])
        self.assertEqual(
            [
                (board["fetched"], board["normalized"], board["skipped"])
                for board in report["boards"]
            ],
            [(1, 1, 1), (1, 1, 1)],
        )

    def test_each_supported_board_uses_its_exact_scope(self) -> None:
        for board_id, expected_scope in (
            ("714", "chuncheon_samcheok"),
            ("873", "gangneung_wonju"),
        ):
            with self.subTest(board_id=board_id):
                processor, live_store, parent_store, _activation_adapter = self.make_processor()

                result = self.process(processor, board_id=board_id)

                self.assertEqual(result.board_id, board_id)
                self.assertEqual(live_store.requests[0].academic_scope_id, expected_scope)
                self.assertEqual(
                    parent_store.binding_requests[0].resolution.academic_scope_id,
                    expected_scope,
                )

    def test_runtime_boundary_returns_only_summary_and_never_receives_payloads_at_activation(self) -> None:
        processor, _live_store, parent_store, activation_adapter = self.make_processor()

        result = self.process(processor)

        binding_id = next(iter(parent_store.binding_resolutions))
        self.assertEqual(activation_adapter.calls, [binding_id])
        self.assertEqual(set(result.__dataclass_fields__), {
            "board_id", "status", "capture_status", "fetched", "normalized",
            "unchanged", "bound", "activated", "review_only", "skipped",
            "activation_statuses",
        })


class AcademicFeedInspectionTests(unittest.TestCase):
    def test_count_active_feeds_uses_read_only_active_feed_head_join(self) -> None:
        connection = _Connection()
        psycopg = types.ModuleType("psycopg")
        psycopg.connect = lambda *_args, **_kwargs: connection

        with patch.dict(sys.modules, {"psycopg": psycopg}):
            count = count_active_academic_feeds(database_url="postgresql://test")

        self.assertEqual(count, 2)
        statements = "\n".join(connection.cursor_value.statements)
        self.assertIn("SET TRANSACTION READ ONLY", statements)
        self.assertIn("subscription_feed", statements)
        self.assertIn("academic_direct_feed_registration", statements)
        self.assertIn("subscription_profile_head", statements)
        self.assertIn("feed.status = 'active'", statements)
        self.assertIn("head.status = 'active'", statements)
        self.assertTrue(connection.closed)

    def test_feed_snapshot_hashes_token_and_rendered_ics_without_retaining_token(self) -> None:
        resolved = ResolvedDirectFeed(
            profile={"profileId": "profile_123"},
            academic_scope_ids=("chuncheon_samcheok",),
            subscription_bundles=("spring_summer",),
            subscribed_at="2026-07-29T00:00:00Z",
            feed_id="feed_123",
            calendar_name="Academic",
            status="active",
        )
        rendered = RenderedDirectFeed(body=b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n", event_count=3)

        with (
            patch(
                "noticepilot_academic_schedule_operator_runtime.resolve_direct_feed",
                return_value=resolved,
            ),
            patch(
                "noticepilot_academic_schedule_operator_runtime.render_direct_feed",
                return_value=rendered,
            ),
        ):
            snapshot = render_academic_feed_snapshot(
                database_url="postgresql://test", token="secret-token-value",
            )

        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(snapshot.feed_id, "feed_123")
        self.assertEqual(snapshot.profile_id, "profile_123")
        self.assertEqual(snapshot.token_fingerprint, hashlib.sha256(b"secret-token-value").hexdigest()[:12])
        self.assertEqual(snapshot.event_count, 3)
        self.assertEqual(snapshot.ics_sha256, hashlib.sha256(rendered.body).hexdigest())
        self.assertNotIn("secret-token-value", repr(snapshot))

    def test_feed_snapshot_returns_none_when_direct_feed_does_not_resolve(self) -> None:
        with patch(
            "noticepilot_academic_schedule_operator_runtime.resolve_direct_feed",
            return_value=None,
        ):
            self.assertIsNone(
                render_academic_feed_snapshot(
                    database_url="postgresql://test", token="secret-token-value",
                )
            )
