from __future__ import annotations

import unittest

from noticepilot_published_notice_calendar import ListingCheckpointUpdate


try:
    from persistence.postgres_published_notice_calendar_store import (
        PostgresPublishedNoticeCalendarStore,
        PublishedNoticeCalendarStoreError,
        PublishedNoticeObservationBatchItem,
    )
except ImportError:
    PublishedNoticeObservationBatchItem = None
    from persistence.postgres_published_notice_calendar_store import (
        PostgresPublishedNoticeCalendarStore,
        PublishedNoticeCalendarStoreError,
    )


class PublishedNoticeBatchStoreBoundaryTests(unittest.TestCase):
    def test_batch_item_contract_exists(self) -> None:
        self.assertIsNotNone(
            PublishedNoticeObservationBatchItem,
            "PublishedNoticeObservationBatchItem is missing",
        )

    @unittest.skipIf(
        PublishedNoticeObservationBatchItem is None,
        "batch item is not implemented",
    )
    def test_duplicate_board_batch_fails_before_connecting(self) -> None:
        connections: list[int] = []

        def forbidden_connection() -> object:
            connections.append(1)
            raise AssertionError("invalid batch must fail before SQL")

        store = PostgresPublishedNoticeCalendarStore(
            "postgresql://unused.invalid/noticepilot_test",
            connection_factory=forbidden_connection,
        )
        item = PublishedNoticeObservationBatchItem(
            institution_id="kangwon.ac.kr",
            board_id="720",
            listings=(),
            checkpoint_update=None,
        )

        with self.assertRaises(PublishedNoticeCalendarStoreError):
            store.apply_observation_batch(observations=(item, item))

        self.assertEqual(connections, [])

    def test_two_board_batch_uses_one_transaction_and_rolls_back_on_late_failure(self) -> None:
        class Transaction:
            def __init__(self) -> None:
                self.entered = 0
                self.rolled_back = False

            def __enter__(self) -> "Transaction":
                self.entered += 1
                return self

            def __exit__(self, error_type: object, *_args: object) -> None:
                self.rolled_back = error_type is not None

        class Cursor:
            def __init__(self, *, fail_second_checkpoint: bool) -> None:
                self.fail_second_checkpoint = fail_second_checkpoint
                self.checkpoint_inserts = 0
                self.result: object = None

            def __enter__(self) -> "Cursor":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def execute(self, query: object, _parameters: object = None) -> None:
                sql = str(query)
                if "FROM noticepilot.published_notice_collection_checkpoint" in sql:
                    self.result = None
                elif "SELECT notice_id" in sql:
                    self.result = []
                elif "INSERT INTO noticepilot.published_notice_collection_checkpoint" in sql:
                    self.checkpoint_inserts += 1
                    if self.fail_second_checkpoint and self.checkpoint_inserts == 2:
                        raise RuntimeError("injected late checkpoint failure")
                    self.result = None
                else:
                    self.result = None

            def fetchone(self) -> object:
                return self.result

            def fetchall(self) -> list[object]:
                return self.result if isinstance(self.result, list) else []

        class Connection:
            def __init__(self, *, fail_second_checkpoint: bool) -> None:
                self.transaction_value = Transaction()
                self.cursor_value = Cursor(
                    fail_second_checkpoint=fail_second_checkpoint
                )
                self.closed = False

            def transaction(self) -> Transaction:
                return self.transaction_value

            def cursor(self) -> Cursor:
                return self.cursor_value

            def close(self) -> None:
                self.closed = True

        def observations() -> tuple[object, ...]:
            return tuple(
                PublishedNoticeObservationBatchItem(
                    institution_id="kangwon.ac.kr",
                    board_id=board_id,
                    listings=(),
                    checkpoint_update=ListingCheckpointUpdate(
                        institution_id="kangwon.ac.kr",
                        board_id=board_id,
                        expected_generation=None,
                        next_frontier_notice_ids=("9003", "9002", "9001"),
                        bootstrap_completed=True,
                        observed_at="2026-08-22T00:00:00Z",
                    ),
                )
                for board_id in ("720", "721")
            )

        for fail, expected_error in ((False, False), (True, True)):
            with self.subTest(fail=fail):
                connection = Connection(fail_second_checkpoint=fail)
                store = PostgresPublishedNoticeCalendarStore(
                    "postgresql://unused.invalid/noticepilot_test",
                    connection_factory=lambda value=connection: value,
                )
                store._jsonb = lambda value: value

                if expected_error:
                    with self.assertRaises(PublishedNoticeCalendarStoreError):
                        store.apply_observation_batch(observations=observations())
                else:
                    results = store.apply_observation_batch(
                        observations=observations()
                    )
                    self.assertEqual(len(results), 2)
                    self.assertTrue(
                        all(result.checkpoint_advanced for result in results)
                    )

                self.assertEqual(connection.transaction_value.entered, 1)
                self.assertEqual(
                    connection.transaction_value.rolled_back,
                    expected_error,
                )
                self.assertTrue(connection.closed)


if __name__ == "__main__":
    unittest.main()
