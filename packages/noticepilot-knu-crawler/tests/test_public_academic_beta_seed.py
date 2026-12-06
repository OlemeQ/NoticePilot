from __future__ import annotations

from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _seed_module():
    try:
        return importlib.import_module("noticepilot_public_academic_beta_seed")
    except ModuleNotFoundError:
        raise AssertionError("public academic beta seed behavior is missing") from None


def _fixture(name: str) -> dict[str, object]:
    return json.loads((ROOT / "configs" / name).read_text(encoding="utf-8"))


class _Cursor:
    def __init__(
        self,
        evidence_rows: list[tuple[object, ...] | None],
        candidate_batches: list[list[tuple[object, ...]]] | None = None,
    ) -> None:
        self.evidence_rows = list(evidence_rows)
        self.candidate_batches = (
            None if candidate_batches is None else list(candidate_batches)
        )
        self.current: tuple[object, ...] | None = None
        self.last_evidence_row: tuple[object, ...] | None = None
        self.current_rows: list[tuple[object, ...]] = []
        self.executed: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql: str, params: object = None) -> None:
        self.executed.append((sql, params))
        if "FROM noticepilot.source_notice" in sql:
            self.current = self.evidence_rows.pop(0)
            self.last_evidence_row = self.current
            self.current_rows = []
        elif "FROM noticepilot.academic_calendar_event_activation oa" in sql:
            self.current = None
            if self.candidate_batches is not None:
                self.current_rows = self.candidate_batches.pop(0)
            else:
                row = self.last_evidence_row
                if (
                    row is not None
                    and row[4] is not None
                    and row[6] is not None
                    and row[7] is not None
                    and row[8] is not None
                ):
                    source_notice_id = params[0]
                    self.current_rows = [
                        (
                            row[4],
                            row[6],
                            row[7],
                            row[8],
                            source_notice_id if row[5] is not None else None,
                        )
                    ]
                else:
                    self.current_rows = []
        else:
            self.current = None
            self.current_rows = []

    def fetchone(self):
        return self.current

    def fetchall(self):
        return self.current_rows


class _Connection:
    def __init__(
        self,
        evidence_rows: list[tuple[object, ...] | None],
        candidate_batches: list[list[tuple[object, ...]]] | None = None,
    ) -> None:
        self.cursor_instance = _Cursor(evidence_rows, candidate_batches)
        self.closed = False

    def cursor(self):
        return self.cursor_instance

    def close(self) -> None:
        self.closed = True


class PublicAcademicBetaSeedTests(unittest.TestCase):
    def test_builds_only_fixed_scope_ordinals_with_literal_deterministic_identity(self) -> None:
        seed = _seed_module()

        inputs = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )

        self.assertEqual(
            [value.source_payload["row"]["sourceOrdinal"] for value in inputs],
            [1, 2, 3, 4, 5, 6, 7, 8, 9, 12],
        )
        self.assertEqual(len(inputs), 10)
        self.assertEqual({value.academic_scope_id for value in inputs}, {"chuncheon_samcheok"})
        self.assertEqual(
            [value.subscription_bundle for value in inputs],
            [
                "spring_summer",
                "spring_summer",
                "spring_summer",
                "spring_summer",
                "spring_summer",
                "fall_winter",
                "fall_winter",
                "fall_winter",
                "fall_winter",
                "spring_summer",
            ],
        )
        self.assertEqual(
            inputs[0].source_notice_id,
            "acadparentsrc_83106a0cf431f45a022915ee772994d2",
        )
        self.assertEqual(
            inputs[0].event_projection["id"],
            "acadparentcand_83106a0cf431f45a022915ee772994d2",
        )
        self.assertNotIn("2026-07-30", inputs[0].source_notice_id)

    def test_payload_is_exact_nested_parent_document_without_top_level_aliases(self) -> None:
        seed = _seed_module()
        parent_schedule = _fixture(
            "academic_parent_schedules/knu_2026_academic_calendar.v0.1.json"
        )

        value = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[0]

        self.assertEqual(
            set(value.source_payload),
            {
                "schemaVersion",
                "officialSchedulePageUrl",
                "parentDocument",
                "parentRowId",
                "row",
            },
        )
        self.assertEqual(value.source_payload["parentDocument"], parent_schedule["parentDocument"])
        self.assertNotIn("parentDocumentId", value.source_payload)
        self.assertNotIn("parentDocumentSha256", value.source_payload)
        self.assertNotIn("academicYear", value.source_payload)
        self.assertNotIn("officialDownloadUrl", value.source_payload)
        self.assertEqual(
            value.source_url,
            "https://www.kangwon.ac.kr/ko/bbs/714/list.do",
        )
        self.assertEqual(
            value.event_projection["sourceUrl"],
            "https://www.kangwon.ac.kr/ko/bbs/714/list.do",
        )
        self.assertNotEqual(
            value.source_url,
            value.source_payload["parentDocument"]["officialDownloadUrl"],
        )

    def test_payload_validator_rejects_missing_extra_and_top_level_alias_fields(self) -> None:
        seed = _seed_module()
        payload = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[0].source_payload
        invalid_payloads = []
        missing_nested = deepcopy(payload)
        del missing_nested["parentDocument"]["institutionId"]
        invalid_payloads.append(missing_nested)
        extra_nested = deepcopy(payload)
        extra_nested["parentDocument"]["digest"] = "f" * 64
        invalid_payloads.append(extra_nested)
        top_level_alias = deepcopy(payload)
        top_level_alias["parentDocumentId"] = "knu-academic-calendar-2026"
        invalid_payloads.append(top_level_alias)
        conflicting_alias = deepcopy(payload)
        conflicting_alias["parentDocumentSha256"] = "0" * 64
        invalid_payloads.append(conflicting_alias)

        for invalid in invalid_payloads:
            with self.subTest(keys=set(invalid)):
                with self.assertRaisesRegex(
                    seed.PublicAcademicBetaSeedError,
                    "^seed_payload_contract_invalid$",
                ):
                    seed.validate_public_academic_beta_seed_payload(invalid)

    def test_registry_authority_failure_happens_before_persistence(self) -> None:
        seed = _seed_module()
        wrong_url = _fixture("academic_live_source_registry.v0.1.json")
        wrong_url["sources"][0]["listUrl"] = (
            "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026"
        )
        missing = _fixture("academic_live_source_registry.v0.1.json")
        missing["sources"] = missing["sources"][1:]
        duplicate = _fixture("academic_live_source_registry.v0.1.json")
        duplicate["sources"][1] = deepcopy(duplicate["sources"][0])

        for registry in (wrong_url, missing, duplicate):
            with self.subTest(registry=registry):
                direct_feed = importlib.import_module(
                    "noticepilot_postgres_direct_feed"
                )
                with patch.object(
                    direct_feed,
                    "persist_public_academic_beta_seed_inputs",
                ) as persistence:
                    with self.assertRaisesRegex(
                        seed.PublicAcademicBetaSeedError,
                        "^seed_authority_invalid$",
                    ):
                        seed.seed_public_academic_beta(
                            database_url="unused",
                            registry=registry,
                            observed_at="2026-07-30T00:00:00+00:00",
                        )
                    persistence.assert_not_called()

    def test_conflict_in_later_identity_fails_before_any_batch_mutation(self) -> None:
        seed = _seed_module()
        direct_feed = importlib.import_module("noticepilot_postgres_direct_feed")
        self.assertTrue(
            hasattr(direct_feed, "persist_public_academic_beta_seed_inputs"),
            "transaction-safe seed conflict gate is missing",
        )
        values = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[:2]
        value = values[1]
        exact = [
            value.content_hash,
            value.source_payload,
            value.source_url,
            value.source_post_id,
            "evt_" + "a" * 32,
            value.projection_digest,
            "evrev_" + "b" * 32,
            1,
            {"projection": value.event_projection},
        ]
        payload_conflict = deepcopy(value.source_payload)
        payload_conflict["row"]["normalizedTitle"] = "different"
        projection_conflict = {**value.event_projection, "title": "different"}
        variants = {
            "content_hash": (0, "0" * 64),
            "source_payload": (1, payload_conflict),
            "canonical_source_url": (
                2,
                "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
            ),
            "source_post_id": (3, "different-parent-row"),
            "projection_digest": (5, "0" * 64),
            "active_projection": (8, {"projection": projection_conflict}),
        }

        for field, (index, changed) in variants.items():
            existing_conflict = list(exact)
            existing_conflict[index] = changed
            connection = _Connection([None, tuple(existing_conflict)])
            persisted: list[object] = []
            with self.subTest(field=field), patch.object(
                direct_feed,
                "persist_existing_crawler_academic_input",
                side_effect=lambda *args, **kwargs: persisted.append((args, kwargs)),
            ):
                with self.assertRaisesRegex(
                    direct_feed.DirectFeedPersistenceError,
                    "^seed_identity_conflict$",
                ):
                    direct_feed.persist_public_academic_beta_seed_inputs(
                        values,
                        database_url="unused",
                        connection_factory=lambda: connection,
                    )
                self.assertEqual(persisted, [])
                self.assertTrue(connection.closed)
                self.assertTrue(
                    any(
                        "pg_advisory_lock" in sql
                        for sql, _params in connection.cursor_instance.executed
                    )
                )
                self.assertTrue(
                    any(
                        "pg_advisory_unlock" in sql
                        for sql, _params in connection.cursor_instance.executed
                    )
                )

    def test_ambiguous_or_foreign_bound_orphan_fails_before_batch_mutation(
        self,
    ) -> None:
        seed = _seed_module()
        direct_feed = importlib.import_module("noticepilot_postgres_direct_feed")
        values = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[:2]
        value = values[1]
        first_event_id = "evt_" + "a" * 32
        first_revision_id = "evrev_" + "b" * 32
        exact_source_with_selected_orphan = (
            value.content_hash,
            value.source_payload,
            value.source_url,
            value.source_post_id,
            first_event_id,
            None,
            first_revision_id,
            1,
            {"projection": value.event_projection},
        )
        first_candidate = (
            first_event_id,
            first_revision_id,
            1,
            {"projection": value.event_projection},
            None,
        )
        conflicts = {
            "multiple_active_orphans": [
                first_candidate,
                (
                    "evt_" + "c" * 32,
                    "evrev_" + "d" * 32,
                    1,
                    {"projection": value.event_projection},
                    None,
                ),
            ],
            "foreign_source_binding": [
                (*first_candidate[:4], "ordinary-source-notice")
            ],
        }

        for case, candidates in conflicts.items():
            connection = _Connection(
                [None, exact_source_with_selected_orphan],
                candidate_batches=[[], candidates],
            )
            store = Mock()
            store.load_active_context.return_value = None
            store.activate.return_value = Mock(
                calendar_event_id="evt_" + "e" * 32,
                active_revision_id="evrev_" + "f" * 32,
                head_generation=1,
            )
            with (
                self.subTest(case=case),
                patch.object(direct_feed, "_upsert_source") as source_mutation,
                patch.object(
                    direct_feed,
                    "persist_existing_crawler_academic_input",
                    wraps=direct_feed.persist_existing_crawler_academic_input,
                ) as persistence,
                patch.object(
                    direct_feed,
                    "_existing_event_for_source",
                    return_value=None,
                ),
                patch.object(
                    direct_feed,
                    "PostgresAcademicCompanionStore",
                    return_value=store,
                ),
                patch.object(direct_feed, "_upsert_binding"),
            ):
                with self.assertRaisesRegex(
                    direct_feed.DirectFeedPersistenceError,
                    "^seed_identity_conflict$",
                ):
                    direct_feed.persist_public_academic_beta_seed_inputs(
                        values,
                        database_url="unused",
                        connection_factory=lambda: connection,
                    )
                persistence.assert_not_called()
                source_mutation.assert_not_called()

    def test_prechecked_orphan_event_is_fixed_for_binding_recovery(self) -> None:
        seed = _seed_module()
        direct_feed = importlib.import_module("noticepilot_postgres_direct_feed")
        value = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[0]
        selected_event_id = "evt_" + "a" * 32
        selected_revision_id = "evrev_" + "b" * 32
        exact_source_with_orphan = (
            value.content_hash,
            value.source_payload,
            value.source_url,
            value.source_post_id,
            selected_event_id,
            None,
            selected_revision_id,
            1,
            {"projection": value.event_projection},
        )
        connection = _Connection(
            [exact_source_with_orphan],
            candidate_batches=[
                [
                    (
                        selected_event_id,
                        selected_revision_id,
                        1,
                        {"projection": value.event_projection},
                        None,
                    )
                ]
            ],
        )
        wrong_event_id = "evt_" + "c" * 32
        store = Mock()

        def active_context(event_id):
            return {
                "calendarEvent": {
                    "calendarEventId": event_id,
                    "activeRevisionId": selected_revision_id,
                },
                "revisions": [
                    {
                        "revisionId": selected_revision_id,
                        "projection": value.event_projection,
                    }
                ],
                "headGeneration": 1,
            }

        store.load_active_context.side_effect = active_context
        store.activate.side_effect = AssertionError(
            "exact orphan recovery must not create a revision"
        )
        binding_connection = _Connection([])

        with (
            patch.object(direct_feed, "_upsert_source"),
            patch.object(
                direct_feed,
                "_existing_event_for_source",
                return_value=wrong_event_id,
            ) as broad_event_search,
            patch.object(
                direct_feed,
                "PostgresAcademicCompanionStore",
                return_value=store,
            ),
            patch.object(
                direct_feed,
                "_connect",
                return_value=binding_connection,
            ),
            patch.object(direct_feed, "_upsert_binding") as binding_write,
        ):
            result = direct_feed.persist_public_academic_beta_seed_inputs(
                (value,),
                database_url="unused",
                connection_factory=lambda: connection,
            )

        self.assertEqual(result.results[0].calendar_event_id, selected_event_id)
        broad_event_search.assert_not_called()
        store.activate.assert_not_called()
        binding_write.assert_called_once_with(value, selected_event_id, "unused")

    def test_identical_batch_rerun_returns_without_source_event_or_revision_mutation(self) -> None:
        seed = _seed_module()
        direct_feed = importlib.import_module("noticepilot_postgres_direct_feed")
        self.assertTrue(
            hasattr(direct_feed, "persist_public_academic_beta_seed_inputs"),
            "transaction-safe seed conflict gate is missing",
        )
        value = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[0]
        existing = (
            value.content_hash,
            value.source_payload,
            value.source_url,
            value.source_post_id,
            "evt_" + "a" * 32,
            value.projection_digest,
            "evrev_" + "b" * 32,
            1,
            {"projection": value.event_projection},
        )
        connection = _Connection([existing])
        persisted: list[object] = []

        with patch.object(
            direct_feed,
            "persist_existing_crawler_academic_input",
            side_effect=lambda *args, **kwargs: persisted.append((args, kwargs)),
        ):
            result = direct_feed.persist_public_academic_beta_seed_inputs(
                (value,),
                database_url="unused",
                connection_factory=lambda: connection,
            )

        self.assertEqual(result.seeded_count, 0)
        self.assertEqual(result.already_applied_count, 1)
        self.assertEqual(persisted, [])

    def test_first_batch_persists_each_validated_input_once(self) -> None:
        seed = _seed_module()
        direct_feed = importlib.import_module("noticepilot_postgres_direct_feed")
        self.assertTrue(
            hasattr(direct_feed, "persist_public_academic_beta_seed_inputs"),
            "transaction-safe seed persistence is missing",
        )
        values = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )
        connection = _Connection([None] * len(values))
        persisted: list[object] = []

        def persist(value, **_kwargs):
            persisted.append(value)
            index = len(persisted)
            return direct_feed.PersistResult(
                "evt_" + f"{index:032x}",
                "evrev_" + f"{index:032x}",
                1,
            )

        with patch.object(
            direct_feed,
            "persist_existing_crawler_academic_input",
            side_effect=persist,
        ):
            result = direct_feed.persist_public_academic_beta_seed_inputs(
                values,
                database_url="unused",
                connection_factory=lambda: connection,
            )

        self.assertEqual(result.seeded_count, 10)
        self.assertEqual(result.already_applied_count, 0)
        self.assertEqual(persisted, list(values))

    def test_reserved_seed_identity_cannot_bypass_the_batch_lock(self) -> None:
        seed = _seed_module()
        direct_feed = importlib.import_module("noticepilot_postgres_direct_feed")
        value = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[0]

        with patch.object(direct_feed, "_upsert_source") as source_mutation:
            with self.assertRaisesRegex(
                direct_feed.DirectFeedPersistenceError,
                "^reserved public academic seed identity$",
            ):
                direct_feed.persist_existing_crawler_academic_input(
                    value,
                    database_url="unused",
                )

        source_mutation.assert_not_called()

    def test_source_exact_partial_rows_resume_only_after_complete_batch_precheck(self) -> None:
        seed = _seed_module()
        direct_feed = importlib.import_module("noticepilot_postgres_direct_feed")
        values = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[:2]
        exact_source_only = (
            values[0].content_hash,
            values[0].source_payload,
            values[0].source_url,
            values[0].source_post_id,
            None,
            None,
            None,
            None,
            None,
        )
        exact_orphan_activation = (
            values[1].content_hash,
            values[1].source_payload,
            values[1].source_url,
            values[1].source_post_id,
            "evt_" + "c" * 32,
            None,
            "evrev_" + "d" * 32,
            1,
            {"projection": values[1].event_projection},
        )
        connection = _Connection([exact_source_only, exact_orphan_activation])
        persisted: list[object] = []

        def persist(value, **_kwargs):
            persisted.append(value)
            index = len(persisted)
            return direct_feed.PersistResult(
                "evt_" + f"{index:032x}",
                "evrev_" + f"{index:032x}",
                1,
            )

        with patch.object(
            direct_feed,
            "persist_existing_crawler_academic_input",
            side_effect=persist,
        ):
            try:
                result = direct_feed.persist_public_academic_beta_seed_inputs(
                    values,
                    database_url="unused",
                    connection_factory=lambda: connection,
                )
            except direct_feed.DirectFeedPersistenceError:
                self.fail(
                    "source-exact partial persistence was treated as an identity conflict"
                )

        self.assertEqual(result.seeded_count, 2)
        self.assertEqual(result.already_applied_count, 0)
        self.assertEqual(persisted, list(values))

    def test_existing_persistence_repairs_missing_binding_without_new_revision(self) -> None:
        seed = _seed_module()
        direct_feed = importlib.import_module("noticepilot_postgres_direct_feed")
        value = seed.build_public_academic_beta_seed_inputs(
            observed_at="2026-07-30T00:00:00+00:00"
        )[0]
        event_id = "evt_" + "a" * 32
        revision_id = "evrev_" + "b" * 32
        store = Mock()
        store.load_active_context.return_value = {
            "calendarEvent": {
                "calendarEventId": event_id,
                "activeRevisionId": revision_id,
            },
            "revisions": [
                {
                    "revisionId": revision_id,
                    "projection": value.event_projection,
                }
            ],
            "headGeneration": 1,
        }
        store.activate.side_effect = AssertionError(
            "partial binding repair must not create a revision"
        )
        binding_connection = _Connection([])
        binding_connection.cursor_instance.current = None

        token = direct_feed._PUBLIC_ACADEMIC_SEED_WRITE.set(True)
        try:
            with (
                patch.object(direct_feed, "_upsert_source"),
                patch.object(
                    direct_feed,
                    "_existing_event_for_source",
                    return_value=event_id,
                ),
                patch.object(
                    direct_feed,
                    "PostgresAcademicCompanionStore",
                    return_value=store,
                ),
                patch.object(
                    direct_feed,
                    "_connect",
                    return_value=binding_connection,
                ),
                patch.object(direct_feed, "_upsert_binding") as binding_write,
            ):
                result = direct_feed.persist_existing_crawler_academic_input(
                    value,
                    database_url="unused",
                )
        finally:
            direct_feed._PUBLIC_ACADEMIC_SEED_WRITE.reset(token)

        self.assertEqual(
            result,
            direct_feed.PersistResult(event_id, revision_id, 1),
        )
        store.activate.assert_not_called()
        binding_write.assert_called_once_with(value, event_id, "unused")


if __name__ == "__main__":
    unittest.main()
