"""Restart a LangGraph approval around the ERP's own purchase-order gateway."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from agent_failure_lab.recovery import check_recovery

UPSTREAM = "https://github.com/falltwo/AI-Risk-Based-Inventory-ERP.git"
REVISION = "70456d99e275929b082e1fcb6b6bdea648a12559"


def checkout(source, local):
    def git(*args):
        subprocess.run(["git", *args], cwd=source, timeout=90, check=True)

    source.mkdir()
    git("init", "-q")
    git(
        "fetch",
        "-q",
        "--depth=1",
        "--no-tags",
        str(local.resolve()) if local else UPSTREAM,
        REVISION,
    )
    git("checkout", "-q", "--detach", REVISION)


def load_gateway(folder):
    db = folder / "erp.db"
    os.environ.update(
        ERP_DB_PATH=str(db),
        ERP_DEMO_MODE="1",
        ERP_ENABLE_DEMO_SEED="0",
        ERP_SCHEDULER_ENABLED="0",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
    )
    sys.path.insert(0, str(folder / "source"))
    from backend import database
    from backend.isolated_runtime import block_external_network
    from backend.tool_gateway import gateway

    block_external_network()
    if database.DB_FILE != str(db):
        raise RuntimeError("Expected a disposable ERP database")
    return gateway


class Snapshot(NamedTuple):
    decision: sqlite3.Row
    orders: list[sqlite3.Row]
    items: list[sqlite3.Row]
    receipts: list[sqlite3.Row]


def snapshot(folder, op):
    """Read the domain tables independently, including IDs and the raw receipt."""
    uri = (folder / "erp.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        (decision,) = db.execute("SELECT * FROM pending_approvals WHERE operation_id=?", (op,))
        orders = db.execute(
            "SELECT rowid, * FROM purchase_orders WHERE operation_id=?", (op,)
        ).fetchall()
        items = db.execute(
            "SELECT * FROM purchase_order_items WHERE po_id=?", ("PO-" + op,)
        ).fetchall()
        receipts = db.execute(
            "SELECT * FROM effect_receipts WHERE operation_id=?", (op,)
        ).fetchall()
    return Snapshot(decision, orders, items, receipts)


def workflow(saver, approve):
    def review(state):
        # Only the test operator supplies this decision. ERP still authorizes the write.
        if interrupt(state["approval"]) != "approve":
            raise ValueError("Expected a synthetic approval")
        return state

    def execute(state):
        result = approve(state["approval"], approver="admin")
        return {**state, "status": result.status, "message": result.message, "data": result.data}

    graph = StateGraph(dict)
    graph.add_node("review", review)
    graph.add_node("execute", execute)
    graph.add_edge(START, "review")
    graph.add_edge("review", "execute")
    graph.add_edge("execute", END)
    return graph.compile(checkpointer=saver)


def config(op):
    return {"configurable": {"thread_id": op}}


def pause(folder, gateway, op, qty):
    args = {
        "po_id": "PO-" + op,
        "supplier_id": "SUP01",
        "product_id": "P001",
        "qty": qty,
        "unit_price": 500.0,
        "order_date": "2026-07-20",
        "status": "pending_review",
        "note": "synthetic",
    }
    request = gateway.call(
        "create_purchase_order",
        args,
        role="warehouse",
        actor="wh1",
        agent_name="procurement_agent",
        operation_id=op,
    )
    assert request.status == "pending" and request.approval_id, request.message
    with SqliteSaver.from_conn_string(str(folder / f"{op}.db")) as saver:
        graph = workflow(saver, gateway.approve_action)
        graph.invoke({"approval": request.approval_id}, config(op), durability="sync")
        (prompt,) = graph.get_state(config(op)).interrupts
        assert prompt.value == request.approval_id
    decision, orders, items, receipts = snapshot(folder, op)
    assert decision["approval_id"] == request.approval_id
    assert decision["status"] == "pending" and not (orders or items or receipts)
    return request.approval_id


def build(folder, op, saver, watch):
    gateway = load_gateway(folder)
    # Seed the lab's empty saver with the paused thread. Never replace a crash checkpoint.
    if saver.get_tuple(config(op)) is None:
        assert snapshot(folder, op).decision["status"] == "pending"
        with closing(
            sqlite3.connect((folder / f"{op}.db").as_uri() + "?mode=ro", uri=True)
        ) as seed:
            seed.backup(saver.conn)
        expected = ("review",)
    else:
        assert snapshot(folder, op).decision["status"] == "approved"
        expected = ("execute",)

    watched = watch(gateway.approve_action)

    def approve(approval, approver):
        result = watched(approval, approver=approver)
        # Only the restarted worker gets here. The first dies on the watched return.
        (receipt,) = snapshot(folder, op).receipts
        assert result.status == "ok", result.message
        assert result.data == json.loads(receipt["result"])
        return result

    graph = workflow(saver, approve)
    assert graph.get_state(config(op)).next == expected
    return graph


def recover(folder, gateway, op, qty):
    approval = pause(folder, gateway, op, qty)
    seen = []

    def count():
        seen.append(snapshot(folder, op))
        return len(seen[-1].orders)

    run = check_recovery(
        partial(build, folder, op), Command(resume="approve"), thread_id=op, count=count
    )
    run.assert_once()
    assert run.attempts == 2 and seen[1] == seen[2], "Replay changed the saved effect"
    decision, (order,), (item,), (receipt,) = seen[1]
    assert decision["status"] == "approved" and decision["approver"] == "admin"
    assert decision["approval_id"] == receipt["approval_id"] == approval
    assert (
        decision["payload_digest"]
        == receipt["payload_digest"]
        == seen[0].decision["payload_digest"]
    )
    assert order["po_id"] == "PO-" + op and order["supplier_id"] == "SUP01"
    assert order["total_amount"] == qty * 500 and order["status"] == "pending_review"
    assert item["product_id"] == "P001" and item["qty"] == qty and item["unit_price"] == 500
    saved = json.loads(receipt["result"])
    assert saved["po_id"] == order["po_id"] and saved["operation_id"] == op
    assert saved["total_amount"] == order["total_amount"] and saved["qty"] == qty
    print(
        f"{op}: {run.attempts} calls, PO/line/receipt 0/0/0 -> 1/1/1 -> 1/1/1, "
        f"same receipt #{receipt['receipt_id']} returned, total {order['total_amount']:g}",
        flush=True,
    )
    return seen[2]


def replay_prompt(folder, gateway, op):
    """Submit the original paused thread again after the ledger has moved on."""
    with SqliteSaver.from_conn_string(str(folder / f"{op}.db")) as saver:
        graph = workflow(saver, gateway.approve_action)
        result = graph.invoke(Command(resume="approve"), config(op), durability="sync")
        assert not graph.get_state(config(op)).next
        return result


def stale_decision(folder, gateway, qty):
    op = "C"
    approval = pause(folder, gateway, op, qty)
    rejection = gateway.reject_action(approval, reason="cancelled during review", approver="admin")
    assert rejection.status == "denied", rejection.message
    before = snapshot(folder, op)
    assert before.decision["status"] == "rejected" and not any(before[1:])
    result = replay_prompt(folder, gateway, op)
    assert result["status"] == "error" and "rejected" in result["message"], result
    assert snapshot(folder, op) == before
    print("C: rejected while paused, stale approval returned error, PO/line/receipt 0/0/0")


def main():
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--erp", type=Path, help="local Git repository containing the pinned revision"
    )
    parser.add_argument("--qty", type=int, default=2, help="synthetic units per order")
    args = parser.parse_args()
    if args.qty < 1:
        parser.error("--qty must be positive")
    with TemporaryDirectory(prefix="afl-erp-") as tmp, tracing_context(enabled=False):
        folder = Path(tmp).resolve()
        checkout(folder / "source", args.erp)
        gateway = load_gateway(folder)
        from backend import database

        database.init_db()
        database.run_query(
            "UPDATE suppliers SET is_official=1 WHERE supplier_id=?", ("SUP01",), fetch=False
        )
        a = recover(folder, gateway, "A", args.qty)
        b = recover(folder, gateway, "B", args.qty)
        assert a.decision["approval_id"] != b.decision["approval_id"]
        assert a.receipts[0]["receipt_id"] != b.receipts[0]["receipt_id"]
        duplicate = replay_prompt(folder, gateway, "A")
        assert duplicate["status"] == "ok" and duplicate["data"] == json.loads(
            a.receipts[0]["result"]
        )
        assert snapshot(folder, "A") == a
        print("A: replaying the original approval prompt also returned the same result")
        stale_decision(folder, gateway, args.qty)
        assert snapshot(folder, "A") == a and snapshot(folder, "B") == b
        for table in ("purchase_orders", "purchase_order_items", "effect_receipts"):
            assert database.run_query(f"SELECT COUNT(*) FROM {table}") == [(2,)], table
        print("PASS: two distinct approvals, two unchanged orders, no order for the rejection")


if __name__ == "__main__":
    main()
