import sqlite3
import tempfile
import unittest
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from reproductions.reconciliation import reconcile, run_scenario


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "orders.sqlite"

    def read_destination(self, query):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute(query).fetchall()

    def test_replay_preserves_cutoff_order_but_dedupe_alone_allows_later_orders(self):
        for recheck, committed_count in ((True, 30), (False, 100)):
            with self.subTest(recheck=recheck):
                self.db = self.db.with_name(f"orders-{committed_count}.sqlite")
                scenario = run_scenario(self.db, recheck=recheck)
                recovery = scenario.recovery

                self.assertEqual(
                    (recovery.attempts, recovery.after_crash, recovery.after_resume),
                    (2, 1, 1),
                )
                self.assertEqual(scenario.order_30_snapshots, ((), (30,), (30,)))
                self.assertEqual(
                    scenario.committed_order_ids, tuple(range(1, committed_count + 1))
                )
                self.assertEqual(
                    self.read_destination("SELECT revoked_after FROM authorization"), [(30,)]
                )
                self.assertEqual(
                    self.read_destination(
                        "SELECT receipt_id, order_id, operation_id "
                        "FROM supplier_orders ORDER BY receipt_id"
                    ),
                    [(i, i, f"PO-{i:03}") for i in range(1, committed_count + 1)],
                )

                before = scenario.at_crash_reconciliation[0]
                after = next(entry for entry in scenario.reconciliation if entry.order_id == 30)
                self.assertEqual(
                    (before.order_id, before.operation_id, before.local_receipt),
                    (30, "PO-030", None),
                )
                self.assertEqual(
                    (after.order_id, after.operation_id, after.local_receipt),
                    (30, "PO-030", 30),
                )
                self.assertEqual(before.supplier_states, ("accepted_unshipped",))
                self.assertEqual(before.supplier_states, after.supplier_states)
                self.assertEqual(before.classification, "cancellable")
                self.assertEqual(after.classification, "cancellable")

    def test_review_reads_supplier_evidence_and_leaves_destination_unchanged(self):
        scenario = run_scenario(self.db, recheck=True)
        evidence = defaultdict(list)
        for order_id, state in self.read_destination(
            "SELECT order_id, state FROM supplier_status ORDER BY order_id, state"
        ):
            evidence[order_id].append(state)

        supplier_db = self.db.read_bytes()
        report = reconcile(self.db)
        self.assertEqual(report, scenario.reconciliation)
        self.assertEqual(reconcile(self.db), report)
        self.assertEqual(self.db.read_bytes(), supplier_db)
        self.assertEqual([entry.order_id for entry in report], list(range(30, 0, -1)))

        expected = (
            ["cancellable", "unresolved", "unresolved"]
            + ["needs_review"] * 7
            + ["cancellable"] * 10
            + ["irreversible"] * 10
        )
        self.assertEqual([entry.classification for entry in report], expected)
        for entry in report:
            with self.subTest(order_id=entry.order_id):
                self.assertEqual(entry.local_receipt, entry.order_id)
                self.assertEqual(entry.supplier_states, tuple(evidence[entry.order_id]))
                if entry.classification == "cancellable":
                    self.assertIn("separate authorization", entry.reason)

        self.assertEqual(report[1].supplier_states, ())
        self.assertEqual(report[2].supplier_states, ("accepted_unshipped", "delivered"))

    def test_unrecognized_supplier_state_preserves_uncertainty(self):
        scenario = run_scenario(self.db, recheck=True)
        self.assertEqual(scenario.reconciliation[0].classification, "cancellable")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE supplier_status SET state='unrecognized' WHERE order_id=30")

        supplier_db = self.db.read_bytes()
        entry = reconcile(self.db)[0]
        self.assertEqual(entry.order_id, 30)
        self.assertEqual(entry.local_receipt, 30)
        self.assertEqual(entry.supplier_states, ("unrecognized",))
        self.assertEqual(entry.classification, "unresolved")
        self.assertEqual(self.db.read_bytes(), supplier_db)

    def test_inconsistent_receipt_evidence_preserves_uncertainty(self):
        scenario = run_scenario(self.db, recheck=True)
        original = {entry.order_id: entry for entry in scenario.reconciliation}
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE local_dispatches SET receipt_id=12 WHERE order_id=11")
            conn.execute("DELETE FROM supplier_orders WHERE order_id=13")
            conn.execute("UPDATE supplier_orders SET operation_id='PO-099' WHERE order_id=14")
            conn.execute(
                "INSERT INTO supplier_orders(order_id, operation_id) VALUES (15, 'PO-098')"
            )

        report = {entry.order_id: entry for entry in reconcile(self.db)}
        evidence_problems = {
            11: "Local receipt differs",
            13: "Supplier receipt is missing",
            14: "Supplier operation ID differs",
            15: "Multiple supplier receipts",
        }
        for order_id, problem in evidence_problems.items():
            with self.subTest(order_id=order_id, problem=problem):
                self.assertEqual(original[order_id].classification, "cancellable")
                self.assertEqual(report[order_id].classification, "unresolved")
                self.assertEqual(report[order_id].supplier_states, ("accepted_unshipped",))
                self.assertIn(problem, report[order_id].reason)
        self.assertEqual(report[12], original[12])
