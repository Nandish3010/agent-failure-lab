"""Exercise the synthetic Recusal refund in two independent LangGraph workers."""

import argparse
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from functools import partial, wraps
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from langgraph.graph import END, START, MessagesState, StateGraph
from langsmith import tracing_context

from agent_failure_lab.recovery import check_recovery

REVISION = "a1378d4843cf4246f2084f2e48843d4b4ac1dfa4"
UPSTREAM = "https://github.com/NexusFox88/recusal.git"


def prepare(source, checkout):
    """Instrument a disposable checkout. Never edit the supplied repository."""

    def git(*args):
        subprocess.run(["git", "-C", str(source), *args], check=True, timeout=90)

    git("init", "-q")
    repository = str(checkout.resolve()) if checkout else UPSTREAM
    git("fetch", "-q", "--no-tags", "--depth=1", repository, REVISION)
    git("checkout", "-q", "--detach", REVISION)
    git("apply", str(Path(__file__).with_name("fixture.patch").resolve()))


def read_refunds(folder):
    shop = folder / "shop.db"
    if not shop.exists():
        return []
    with closing(sqlite3.connect(shop.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT rowid, order_id, cents FROM refunds ORDER BY rowid").fetchall()


def instrument_tool(folder, reconcile, watch):
    def instrument(refund):
        @watch
        @wraps(refund)
        def submit(order_id, amount_cents):
            if reconcile:
                for _, saved_id, cents in read_refunds(folder):
                    if saved_id == order_id:
                        if cents != amount_cents:
                            raise ValueError("Conflicting refund amount")
                        return "already refunded"
            with (folder / "writes").open("a") as log:
                log.write("attempt\n")
            return refund(order_id, amount_cents)

        return submit

    return instrument


def build(source, folder, reconcile, checkpointer, watch):
    sys.path.insert(0, str(source))
    from examples.langgraph_receipts import build_orders

    instrument = instrument_tool(folder, reconcile, watch)
    node, calls, _, audit, _ = build_orders(folder, instrument)
    from examples.langgraph_gate import tool_message

    (normal,) = [call for call in calls if call["id"] == "normal"]

    def issue(state):
        return {"messages": [tool_message([normal])]}

    def observe(state):
        reply = state["messages"][-1]
        decisions = [e["action"]["decision"] for e in audit.entries]
        outcome = [reply.tool_call_id, reply.status, reply.content, decisions]
        (folder / "reply.json").write_text(json.dumps(outcome))
        return {}

    graph = StateGraph(MessagesState)
    graph.add_node("issue", issue)
    graph.add_node("tools", node)
    graph.add_node("observe", observe)
    graph.add_edge(START, "issue")
    graph.add_edge("issue", "tools")
    graph.add_edge("tools", "observe")
    graph.add_edge("observe", END)
    return graph.compile(checkpointer=checkpointer)


def check_controls(folder):
    """Use the same gate and store after recovery, without injecting another crash."""
    from examples.langgraph_gate import run_in_graph
    from examples.langgraph_receipts import build_orders

    node, calls, *_ = build_orders(folder, instrument_tool(folder, True, lambda fn: fn))
    (normal,) = [call for call in calls if call["id"] == "normal"]

    def invoke(key, order_id, amount):
        call = dict(normal, id=key, args={"order_id": order_id, "amount_cents": amount})
        (reply,) = run_in_graph(node, [call])
        return reply

    before = read_refunds(folder)
    conflict = invoke("conflict", "normal", 2501)
    if conflict.status != "error" or "Conflicting refund amount" not in conflict.content:
        raise AssertionError("A mismatched amount was not flagged")
    if read_refunds(folder) != before:
        raise AssertionError("A conflicting retry changed the refund")
    fresh = invoke("fresh", "other", 2500)
    after = read_refunds(folder)
    if (
        fresh.status != "success"
        or after[:1] != before
        or [r[1:] for r in after[1:]] != [("other", 2500)]
    ):
        raise AssertionError("A separate order should keep its own refund")
    print("Controls passed: mismatched amount rejected, separate order refunded.")


def trial(source, reconcile):
    with TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        samples = []

        def count():
            samples.append(read_refunds(folder))
            return len(samples[-1])

        result = check_recovery(
            partial(build, source, folder, reconcile),
            {"messages": []},
            thread_id="normal",
            count=count,
        )
        result.assert_once()
        writes = (folder / "writes").read_text().splitlines()
        key, status, content, decisions = json.loads((folder / "reply.json").read_text())
        label = "receipt check" if reconcile else "original insert"
        print(
            f"{label} | gated calls {result.attempts} | insert attempts {len(writes)} "
            f"| rows {[len(rows) for rows in samples]} | reply {status} {content.splitlines()[0]}"
        )
        if result.attempts != 2 or key != "normal" or decisions != ["defer", "defer"]:
            raise AssertionError((result, key, decisions))
        if samples[0] or samples[1] != samples[2] or samples[1][0][1:] != ("normal", 2500):
            raise AssertionError(samples)
        if reconcile:
            if len(writes) != 1 or status != "success" or content != "already refunded":
                raise AssertionError("Expected the original receipt to satisfy the retry")
            check_controls(folder)
        elif (
            len(writes) != 2
            or status != "error"
            or "UNIQUE constraint failed: refunds.order_id" not in content
        ):
            raise AssertionError("Expected a rejected second insert")


def main(source):
    sys.path.insert(0, str(source))
    from examples.langgraph_receipts import run_orders

    print(
        "LangGraph",
        version("langgraph"),
        "| SQLite checkpointer",
        version("langgraph-checkpoint-sqlite"),
    )
    with TemporaryDirectory() as tmp:
        rows = run_orders(Path(tmp))
        original = [(r["case"], r["decision"], r["reply"], r["committed"]) for r in rows]
        if original != [
            ("normal", "defer", "success", True),
            ("over_limit", "deny", "error", False),
            ("late", "defer", "error", True),
        ]:
            raise AssertionError(original)
        print("Three original receipt outcomes verified.")
    trial(source, reconcile=False)
    trial(source, reconcile=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--recusal", type=Path, help="Use a local Git repository containing the pinned revision"
    )
    args = parser.parse_args()
    with TemporaryDirectory() as tmp, tracing_context(enabled=False):
        source = Path(tmp).resolve()
        prepare(source, args.recusal)
        main(source)
