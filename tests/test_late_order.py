import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from reproductions import late_order as shop


class LateOrderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_case(self, case):
        path = self.folder / f"{case}.sqlite"
        result = shop.run_scenario(path, case)
        # The worker saved a queue item. No order exists yet.
        recovery = result.recovery
        self.assertEqual(
            (recovery.attempts, recovery.after_crash, recovery.after_resume), (1, 1, 1)
        )
        self.assertEqual(result.at_crash, ())
        self.assertEqual(result.lookups, (None, None, None))
        self.assertEqual(result.replacement_authorized, case == "replacement")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            attempts = db.execute("SELECT attempt FROM queue ORDER BY attempt").fetchall()
            if case in ("missing", "requested"):
                (requested,) = db.execute(
                    "SELECT cancel_requested FROM queue WHERE attempt = 'A'"
                ).fetchone()
                self.assertEqual(requested, int(case == "requested"))
            orders = db.execute("SELECT order_id, attempt, cents FROM orders ORDER BY order_id")
            self.assertEqual(tuple(shop.Order(*row) for row in orders), result.after_late)
        expected = [("A",), ("B",)] if case in ("unsafe", "replacement") else [("A",)]
        self.assertEqual(attempts, expected)
        return result

    def test_retry_on_empty_looks_successful_until_the_original_writer_runs(self):
        result = self.run_case("unsafe")
        replacement = shop.Order(1, "B", 500)
        self.assertIsNone(result.decision)
        self.assertEqual(result.outcome, shop.Decision("applied", 1))
        self.assertEqual(result.at_resume, (replacement,))
        self.assertEqual(result.late, shop.Decision("applied", 2))
        self.assertEqual(result.after_late, (replacement, shop.Order(2, "A", 500)))

    def test_misses_and_cancellation_request_leave_the_outcome_open(self):
        for case in ("missing", "requested"):
            with self.subTest(case=case):
                result = self.run_case(case)
                self.assertIsNone(result.decision)
                self.assertEqual(result.outcome, shop.Decision("unresolved"))
                self.assertEqual(result.at_resume, ())
                self.assertEqual(result.late, shop.Decision("applied", 1))
                self.assertEqual(result.after_late, (shop.Order(1, "A", 500),))

    def test_writer_wins_and_cancellation_returns_the_original_receipt(self):
        result = self.run_case("writer_wins")
        self.assertEqual(result.at_resume, (shop.Order(1, "A", 500),))
        self.assertEqual(result.decision, shop.Decision("applied", 1))
        self.assertEqual(result.outcome, result.decision)
        self.assertEqual(result.late, result.decision)
        self.assertEqual(result.after_late, result.at_resume)

    def test_terminal_cancellation_does_not_authorize_a_replacement(self):
        result = self.run_case("cancelled")
        self.assertEqual(result.decision, shop.Decision("cancelled"))
        self.assertEqual(result.outcome, result.decision)
        self.assertEqual(result.late, result.decision)
        self.assertEqual(result.at_resume, ())
        self.assertEqual(result.after_late, ())

    def test_newly_approved_order_survives_release_of_cancelled_writer(self):
        result = self.run_case("replacement")
        self.assertEqual(result.decision, shop.Decision("cancelled"))
        self.assertEqual(result.outcome, shop.Decision("applied", 1))
        self.assertEqual(result.at_resume, (shop.Order(1, "B", 500),))
        self.assertEqual(result.late, result.decision)
        self.assertEqual(result.after_late, result.at_resume)

    def test_terminal_decisions_survive_replay_and_reject_a_changed_amount(self):
        for settle in (shop.apply, shop.cancel):
            with self.subTest(settle=settle.__name__):
                path = self.folder / f"{settle.__name__}.sqlite"
                shop.create_provider(path)
                shop.enqueue(path, "A", 500)
                decision = settle(path, "A", 500)
                saved = shop.orders(path)
                for operation in (
                    shop.enqueue,
                    shop.lookup,
                    shop.request_cancel,
                    shop.apply,
                    shop.cancel,
                ):
                    with self.assertRaises(ValueError):
                        operation(path, "A", 501)
                shop.enqueue(path, "A", 500)
                self.assertEqual(shop.apply(path, "A", 500), decision)
                self.assertEqual(shop.cancel(path, "A", 500), decision)
                self.assertEqual(shop.orders(path), saved)
