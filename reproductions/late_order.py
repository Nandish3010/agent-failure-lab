"""A queued order can still commit after three accurate, empty order lookups."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from langgraph.graph import END, START, StateGraph

from agent_failure_lab.recovery import RecoveryResult, check_recovery

# Mikhail's review suggested releasing A *after* a replacement has committed.
# https://github.com/Nandish3010/agent-failure-lab/pull/1#issuecomment-8274990359
CENTS = 500


class Order(NamedTuple):
    order_id: int
    attempt: str
    cents: int


class Decision(NamedTuple):
    status: str
    order_id: int | None = None


@dataclass(frozen=True)
class ScenarioResult:
    recovery: RecoveryResult
    at_crash: tuple[Order, ...]
    at_resume: tuple[Order, ...]
    after_late: tuple[Order, ...]
    lookups: tuple[Order | None, ...]
    decision: Decision | None
    outcome: Decision
    late: Decision
    replacement_authorized: bool


def create_provider(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE queue (
                attempt TEXT PRIMARY KEY, cents INTEGER NOT NULL CHECK(cents > 0),
                status TEXT NOT NULL DEFAULT 'queued', order_id INTEGER,
                cancel_requested INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE orders (
                order_id INTEGER PRIMARY KEY, attempt TEXT NOT NULL UNIQUE, cents INTEGER NOT NULL
            );
        """)


def _read(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def _entry(db, attempt, cents):
    row = db.execute(
        "SELECT cents, status, order_id FROM queue WHERE attempt=?", (attempt,)
    ).fetchone()
    if row is None or row[0] != cents:
        raise ValueError(f"Unknown attempt or changed amount for {attempt}")
    return Decision(row[1], row[2])


def enqueue(path, attempt, cents):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO queue(attempt, cents) VALUES (?, ?) ON CONFLICT(attempt) DO NOTHING",
            (attempt, cents),
        )
        _entry(db, attempt, cents)


def orders(path):
    with _read(path) as db:
        return tuple(Order(*r) for r in db.execute("SELECT * FROM orders ORDER BY order_id"))


def lookup(path, attempt, cents):
    with _read(path) as db:
        _entry(db, attempt, cents)
        row = db.execute("SELECT * FROM orders WHERE attempt=?", (attempt,)).fetchone()
        return Order(*row) if row else None


def request_cancel(path, attempt, cents):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if _entry(db, attempt, cents).status == "queued":
            db.execute("UPDATE queue SET cancel_requested=1 WHERE attempt=?", (attempt,))


def _settle(path, attempt, cents, *, cancel):
    # Every writer and final cancellation competes for this same provider lock.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        existing = _entry(db, attempt, cents)
        if existing.status != "queued":
            return existing
        decision = Decision("cancelled")
        if not cancel:
            receipt = db.execute(
                "INSERT INTO orders(attempt, cents) VALUES (?, ?)", (attempt, cents)
            ).lastrowid
            decision = Decision("applied", receipt)
        db.execute("UPDATE queue SET status=?, order_id=? WHERE attempt=?", (*decision, attempt))
        return decision


def apply(path, attempt, cents):
    return _settle(path, attempt, cents, cancel=False)


def cancel(path, attempt, cents):
    return _settle(path, attempt, cents, cancel=True)


class Plan(NamedTuple):
    policy: str
    writer_first: bool = False
    approval_if_asked: tuple[str, int] | None = ("B", CENTS)


CASES = {
    "unsafe": Plan("retry"),
    "missing": Plan("wait"),
    "requested": Plan("request"),
    "writer_wins": Plan("final", writer_first=True),
    "cancelled": Plan("final", approval_if_asked=None),
    "replacement": Plan("final"),
}


def _resolve(path, policy, final_cancel, ask_for_approval):
    lookups = []
    decision = None
    outcome = Decision("unresolved")
    authorized = False
    for _ in range(3):
        order = lookup(path, "A", CENTS)
        lookups.append(order)
        if order is not None:
            outcome = Decision("applied", order.order_id)
            break
    else:
        if policy == "request":
            request_cancel(path, "A", CENTS)
        elif policy == "final":
            decision = final_cancel()
            outcome = decision
            authorized = decision.status == "cancelled" and ask_for_approval("B", CENTS)

        if policy == "retry" or authorized:
            enqueue(path, "B", CENTS)
            outcome = apply(path, "B", CENTS)
    return {"lookups": lookups, "decision": decision, "outcome": outcome, "authorized": authorized}


def _build(path, plan, saver, watch):
    @watch
    def submit():
        enqueue(path, "A", CENTS)

    def final_cancel():
        # Deterministically schedule the writer first in one provider interleaving.
        if plan.writer_first:
            apply(path, "A", CENTS)
        return cancel(path, "A", CENTS)

    def ask_for_approval(attempt, cents):
        return plan.approval_if_asked == (attempt, cents)

    def recover(state):
        # A dispatch marker tells the client it tried A, never whether A committed.
        with closing(sqlite3.connect(path)) as db, db:
            first = db.execute(
                "INSERT INTO client(attempt) VALUES (?) ON CONFLICT DO NOTHING", (state["attempt"],)
            ).rowcount
        if first:
            submit()
        resolution = _resolve(path, plan.policy, final_cancel, ask_for_approval)
        return {"result": json.dumps(resolution)}

    def record(state):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE client SET result=? WHERE attempt='A'", (state["result"],))
        return state

    graph = StateGraph(dict)
    graph.add_node("recover", recover)
    graph.add_node("record", record)
    graph.add_edge(START, "recover")
    graph.add_edge("recover", "record")
    graph.add_edge("record", END)
    return graph.compile(checkpointer=saver)


def run_scenario(path: Path, case: str) -> ScenarioResult:
    """Use a fresh file. The first worker dies after enqueue, before A becomes an order."""
    if case not in CASES:
        raise ValueError(f"Unknown case {case}")
    create_provider(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE client (attempt TEXT PRIMARY KEY, result TEXT)")

    snapshots = []

    def count():
        snapshots.append(orders(path))
        with _read(path) as db:
            rows = db.execute(
                "SELECT cents, status, order_id, cancel_requested FROM queue WHERE attempt='A'"
            ).fetchall()
        if len(snapshots) == 2 and rows != [(CENTS, "queued", None, 0)]:
            raise AssertionError(f"Expected A queued without a decision at crash, found {rows}")
        return len(rows)

    recovery = check_recovery(
        partial(_build, path, CASES[case]), {"attempt": "A"}, thread_id="A", count=count
    )
    recovery.assert_once()  # Counts only A's queue entry, irrespective of completed orders.
    before, at_crash, at_resume = snapshots
    if before or at_crash or recovery.attempts != 1:
        raise AssertionError("Expected one enqueue and no completed order at the crash")
    with _read(path) as db:
        result = json.loads(db.execute("SELECT result FROM client WHERE attempt='A'").fetchone()[0])
        requested = db.execute("SELECT cancel_requested FROM queue WHERE attempt='A'").fetchone()[0]
    if requested != (case == "requested"):
        raise AssertionError("Expected an unconfirmed cancellation request only in requested")

    # The resumed worker has exited. Reopen the provider and let A run, even if B exists.
    late = apply(path, "A", CENTS)
    return ScenarioResult(
        recovery,
        at_crash,
        at_resume,
        orders(path),
        tuple(Order(*row) if row else None for row in result["lookups"]),
        Decision(*result["decision"]) if result["decision"] else None,
        Decision(*result["outcome"]),
        late,
        result["authorized"],
    )


def main():
    a, b = Order(1, "A", CENTS), Order(1, "B", CENTS)
    applied, cancelled, unresolved = (
        Decision("applied", 1),
        Decision("cancelled"),
        Decision("unresolved"),
    )
    # Check the workflow's answer separately from the shop's inventory of orders.
    expected = {
        "unsafe": (None, applied, (b,), Decision("applied", 2), (b, Order(2, "A", CENTS))),
        "missing": (None, unresolved, (), applied, (a,)),
        "requested": (None, unresolved, (), applied, (a,)),
        "writer_wins": (applied, applied, (a,), applied, (a,)),
        "cancelled": (cancelled, cancelled, (), cancelled, ()),
        "replacement": (cancelled, applied, (b,), cancelled, (b,)),
    }
    with TemporaryDirectory(prefix="afl-late-order-") as folder:
        print("A queued for 500 cents. Worker stopped before checkpoint. Three empty lookups.")
        print("Completed orders at resume → after releasing A")
        for case in CASES:
            run = run_scenario(Path(folder) / f"{case}.sqlite", case)
            actual = (run.decision, run.outcome, run.at_resume, run.late, run.after_late)
            if (
                run.lookups != (None,) * 3
                or actual != expected[case]
                or run.replacement_authorized != (case == "replacement")
            ):
                raise AssertionError(f"{case} unexpectedly produced {run}")
            receipt = f" #{run.outcome.order_id}" if run.outcome.order_id else ""
            resumed = ", ".join(o.attempt for o in run.at_resume) or "none"
            final = ", ".join(o.attempt for o in run.after_late) or "none"
            print(f"{case} | workflow {run.outcome.status}{receipt} | orders {resumed} → {final}")


if __name__ == "__main__":
    main()
