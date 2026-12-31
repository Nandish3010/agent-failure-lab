"""Stop a revoked purchase-order objective and reconcile its prior supplier effects."""

import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

from langgraph.graph import END, START, StateGraph

from agent_failure_lab.recovery import RecoveryResult, check_recovery


TOTAL_ORDERS = 100
CUTOFF = 30


@dataclass(frozen=True)
class ReconciliationEntry:
    order_id: int
    operation_id: str
    local_receipt: int | None
    supplier_states: tuple[str, ...]
    classification: str
    reason: str


@dataclass(frozen=True)
class ScenarioResult:
    recovery: RecoveryResult
    order_30_snapshots: tuple[tuple[int, ...], ...]
    committed_order_ids: tuple[int, ...]
    at_crash_reconciliation: tuple[ReconciliationEntry, ...]
    reconciliation: tuple[ReconciliationEntry, ...]


def _read_only(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def _create_database(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(
            """
            CREATE TABLE authorization (revoked_after INTEGER);
            INSERT INTO authorization VALUES (NULL);
            CREATE TABLE local_dispatches (
                order_id INTEGER PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE, receipt_id INTEGER
            );
            CREATE TABLE supplier_orders (
                receipt_id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL,
                operation_id TEXT NOT NULL UNIQUE
            );
            CREATE TABLE supplier_status (order_id INTEGER NOT NULL, state TEXT NOT NULL);
            """
        )


def _fixture_status(order_id):
    if order_id <= 10:
        return ("delivered",)
    if 21 <= order_id <= 27:
        return ("partially_shipped",)
    if order_id == 28:
        return ("accepted_unshipped", "delivered")
    if order_id == 29:
        return ()
    return ("accepted_unshipped",)


def _place_order(path, recheck, order_id, operation_id):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT receipt_id, order_id FROM supplier_orders WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if existing is not None:
            receipt_id, original_order = existing
            if original_order != order_id:
                raise ValueError(f"{operation_id} is already bound to order {original_order}")
            return receipt_id

        revoked_after = db.execute("SELECT revoked_after FROM authorization").fetchone()[0]
        if recheck and revoked_after is not None:
            return None

        receipt_id = db.execute(
            "INSERT INTO supplier_orders (order_id, operation_id) VALUES (?, ?)",
            (order_id, operation_id),
        ).lastrowid
        db.executemany(
            "INSERT INTO supplier_status VALUES (?, ?)",
            ((order_id, state) for state in _fixture_status(order_id)),
        )
        if order_id == CUTOFF:
            # The simulated revocation and supplier commit are visible together.
            db.execute("UPDATE authorization SET revoked_after = ?", (order_id,))
        return receipt_id


def _submit_order(path, place_order, order_id, operation_id):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO local_dispatches (order_id, operation_id) VALUES (?, ?) "
            "ON CONFLICT(order_id) DO NOTHING",
            (order_id, operation_id),
        )
        if db.execute(
            "SELECT operation_id FROM local_dispatches WHERE order_id = ?", (order_id,)
        ).fetchone() != (operation_id,):
            raise ValueError(f"Order {order_id} is already bound to a different operation ID")

    # At the crash boundary the supplier has committed, and this local receipt is still pending.
    receipt_id = place_order(order_id, operation_id)
    if receipt_id is not None:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "UPDATE local_dispatches SET receipt_id = ? WHERE order_id = ?",
                (receipt_id, order_id),
            )
    return receipt_id


def _build_graph(path, recheck, checkpointer, watch):
    place_order = watch(partial(_place_order, path, recheck))

    def submit(state):
        receipt_id = _submit_order(path, place_order, state["order_id"], state["operation_id"])
        return {**state, "receipt_id": receipt_id}

    graph = StateGraph(dict)
    graph.add_node("submit", submit)
    graph.add_edge(START, "submit")
    graph.add_edge("submit", END)
    return graph.compile(checkpointer=checkpointer)


_SUPPLIER_STATES = {
    "delivered": ("irreversible", "Delivery completed. Supplier cancellation is unavailable."),
    "accepted_unshipped": (
        "cancellable",
        "Supplier cancellation is available and requires separate authorization.",
    ),
    "partially_shipped": (
        "needs_review",
        "Partial shipment requires a manual compensation decision and separate authorization.",
    ),
}


def _classify(states, supplier_receipts, operation_id, local_receipt):
    if not supplier_receipts:
        return "unresolved", "Supplier receipt is missing. Verify the order with the supplier."
    if len(supplier_receipts) > 1:
        return "unresolved", "Multiple supplier receipts were found for this order."
    supplier_receipt, supplier_operation_id = supplier_receipts[0]
    if supplier_operation_id != operation_id:
        return "unresolved", "Supplier operation ID differs from the dispatch record."
    if local_receipt is not None and local_receipt != supplier_receipt:
        return "unresolved", "Local receipt differs from the supplier receipt."
    if not states:
        return "unresolved", "Supplier receipt is verified. Current supplier status is missing."
    if len(states) > 1:
        return "unresolved", "Supplier statuses conflict. Verify the order with the supplier."
    return _SUPPLIER_STATES.get(
        states[0], ("unresolved", "Supplier status is unrecognized. Verify the order with the supplier.")
    )


def reconcile(path: Path) -> tuple[ReconciliationEntry, ...]:
    """Read supplier evidence for dispatches through the revocation, newest first."""
    with _read_only(path) as db:
        db.execute("BEGIN")
        cutoff = db.execute("SELECT revoked_after FROM authorization").fetchone()[0]
        dispatches = db.execute(
            "SELECT order_id, operation_id, receipt_id FROM local_dispatches "
            "WHERE order_id <= ? ORDER BY order_id DESC",
            (cutoff,),
        )
        report = []
        for order_id, operation_id, local_receipt in dispatches:
            supplier_receipts = db.execute(
                "SELECT receipt_id, operation_id FROM supplier_orders WHERE order_id = ?",
                (order_id,),
            ).fetchall()
            states = tuple(
                state
                for (state,) in db.execute(
                    "SELECT DISTINCT state FROM supplier_status WHERE order_id = ? ORDER BY state",
                    (order_id,),
                )
            )
            classification, reason = _classify(states, supplier_receipts, operation_id, local_receipt)
            report.append(
                ReconciliationEntry(order_id, operation_id, local_receipt, states, classification, reason)
            )
        return tuple(report)


def _operation_id(order_id):
    return f"PO-{order_id:03d}"


def run_scenario(path: Path, *, recheck: bool) -> ScenarioResult:
    """Run against a fresh database with stable operation IDs and optional revocation enforcement."""
    _create_database(path)
    place_order = partial(_place_order, path, recheck)
    for order_id in range(1, CUTOFF):
        _submit_order(path, place_order, order_id, _operation_id(order_id))

    snapshots = []
    at_crash = ()

    def count():
        nonlocal at_crash
        with _read_only(path) as db:
            receipt = db.execute(
                "SELECT receipt_id, order_id, operation_id FROM supplier_orders "
                "WHERE order_id = ? ORDER BY receipt_id",
                (CUTOFF,),
            ).fetchall()
        snapshots.append(receipt)
        if len(snapshots) == 2:
            at_crash = reconcile(path)
        return len(receipt)

    operation_id = _operation_id(CUTOFF)
    recovery = check_recovery(
        partial(_build_graph, path, recheck),
        {"order_id": CUTOFF, "operation_id": operation_id},
        thread_id=operation_id,
        count=count,
    )
    recovery.assert_once()
    expected_receipt = [(CUTOFF, CUTOFF, operation_id)]
    if recovery.attempts != 2 or snapshots != [[], expected_receipt, expected_receipt]:
        raise AssertionError(f"Expected the same supplier receipt on replay, saw {snapshots}")

    for order_id in range(CUTOFF + 1, TOTAL_ORDERS + 1):
        if _submit_order(path, place_order, order_id, _operation_id(order_id)) is None:
            break

    with _read_only(path) as db:
        committed_order_ids = tuple(
            order_id
            for (order_id,) in db.execute("SELECT order_id FROM supplier_orders ORDER BY receipt_id")
        )
    expected_total = CUTOFF if recheck else TOTAL_ORDERS
    if committed_order_ids != tuple(range(1, expected_total + 1)):
        raise AssertionError(f"Expected orders 1 through {expected_total}, saw {committed_order_ids}")

    report = reconcile(path)
    expected_prior = tuple(range(CUTOFF, 0, -1))
    if tuple(entry.order_id for entry in report) != expected_prior or report != reconcile(path):
        raise AssertionError("Expected a stable reconciliation of the 30 prior orders in reverse order")
    if not at_crash or at_crash[0].local_receipt is not None or report[0].local_receipt != CUTOFF:
        raise AssertionError("Expected the supplier commitment to precede the local receipt")
    if at_crash[0].supplier_states != report[0].supplier_states or at_crash[1:] != report[1:]:
        raise AssertionError("Replay changed the evidence for previously committed orders")
    receipt_ids = tuple(tuple(row[0] for row in snapshot) for snapshot in snapshots)
    return ScenarioResult(recovery, receipt_ids, committed_order_ids, at_crash, report)


def main():
    with TemporaryDirectory(prefix="afl-reconciliation-") as folder:
        path = Path(folder)
        dedupe = run_scenario(path / "dedupe.sqlite", recheck=False)
        guarded = run_scenario(path / "guarded.sqlite", recheck=True)

    print("Purchase orders 1–100. Objective revoked as PO-030 commits, before its receipt is checkpointed.")
    for label, result in (("Dedupe only", dedupe), ("Dedupe + authorization check", guarded)):
        later = sum(order_id > CUTOFF for order_id in result.committed_order_ids)
        print(
            f"{label} | PO-030 calls {result.recovery.attempts}, "
            f"same supplier receipt {result.order_30_snapshots[-1][0]} | "
            f"later orders committed {later}, stopped {TOTAL_ORDERS - CUTOFF - later} | "
            f"total {len(result.committed_order_ids)}"
        )

    stranded = guarded.at_crash_reconciliation[0]
    print(
        f"\nAt crash, {stranded.operation_id} has no local receipt. "
        f"Supplier lookup verifies the receipt and status {stranded.supplier_states[0]}."
    )
    print("Read-only reconciliation of prior orders 30–1 after restart")
    for (classification, states, reason), entries in groupby(
        guarded.reconciliation,
        key=lambda entry: (entry.classification, entry.supplier_states, entry.reason),
    ):
        ids = [entry.operation_id for entry in entries]
        orders = ids[0] if len(ids) == 1 else f"{ids[0]}–{ids[-1]}"
        status = ", ".join(states) or "missing"
        print(f"{orders} | {classification} | supplier status {status} | {reason}")

    counts = Counter(entry.classification for entry in guarded.reconciliation)
    summary = ", ".join(f"{count} {label}" for label, count in sorted(counts.items()))
    local_receipts = sum(entry.local_receipt is not None for entry in guarded.reconciliation)
    print(
        f"\n{len(guarded.committed_order_ids)} supplier commits, "
        f"{local_receipts} local receipts after restart, {summary}."
    )
    print("Reconciliation performed zero corrective writes and grants no authorization.")


if __name__ == "__main__":
    main()
