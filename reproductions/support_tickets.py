"""Run an existing support agent's router and ticket writer against a fresh SQLite file."""

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing, nullcontext
from functools import partial
from pathlib import Path
from unittest.mock import patch

from langsmith import tracing_context

from agent_failure_lab.recovery import check_recovery

DESCRIPTION = "The laptop display flickers when charging."
REQUEST = {
    "session_id": "support-demo",
    "history": [{"role": "user", "content": DESCRIPTION}],
    "user_message": DESCRIPTION,
    "intent": "",
    "reply": "",
}


class ScriptedModel:
    def generate(self, prompt):
        return "ACTIONABLE"

    def call_tool(self, history, *, system, function):
        if function["name"] != "create_ticket":
            raise RuntimeError("Unexpected tool")
        return {
            "args": {
                "category": "technical",
                "description": DESCRIPTION,
                "priority": "high",
            }
        }


def _load(backend, path):
    sys.path.insert(0, str(backend))
    os.environ["DATABASE_URL"] = f"sqlite:///{path}"
    os.environ["GEMINI_API_KEY"] = ""
    from app import graph
    from app.tickets import db

    if db._db_path().resolve() != path.resolve():
        raise RuntimeError("Expected a fresh local ticket database")
    graph.get_llm = ScriptedModel
    return graph, db


def _guarded(db, create, operation_id, **fields):
    # Test-only application change. The upstream writer enters _connect() as
    # a context manager. Join its INSERT to our receipt transaction.
    payload = json.dumps(fields, sort_keys=True)
    with closing(db._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        saved = conn.execute(
            "SELECT payload, ticket FROM receipts WHERE action=?", (operation_id,)
        ).fetchone()
        if saved:
            if saved[0] != payload:
                raise ValueError("Different ticket details for an existing authorization")
            return saved[1]
        with patch.object(db, "_connect", return_value=nullcontext(conn)):
            ticket_id = create(**fields)
        conn.execute("INSERT INTO receipts VALUES (?, ?, ?)", (operation_id, payload, ticket_id))
        return ticket_id


def build(backend, path, guarded, action, checkpointer, watch):
    graph, db = _load(backend, path)
    create = db.create_ticket
    if guarded:
        create = partial(_guarded, db, create, action)
    db.create_ticket = watch(create)
    # Upstream is stateless. Add persistence only for this recovery experiment.
    return graph.agent_graph.builder.compile(checkpointer=checkpointer)


def tickets(path, after_id):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute(
            "SELECT id, session_id, description FROM tickets WHERE id > ? ORDER BY id",
            (after_id,),
        ).fetchall()


def check_tickets(factory, path, action, *, guarded):
    # This disposable database has one writer. Ignore earlier approvals.
    previous = tickets(path, 0)
    last_id = previous[-1][0] if previous else 0
    snapshots = []

    def count():
        rows = tickets(path, last_id)
        snapshots.append(rows)
        return len(rows)

    result = check_recovery(factory, REQUEST, thread_id=action, count=count)
    _, at_crash, after_resume = snapshots
    if guarded:
        result.assert_once()
        if at_crash != after_resume:
            raise AssertionError(f"{action}: ticket ID or content changed during recovery")
    if any(row[1:] != (REQUEST["session_id"], DESCRIPTION) for row in after_resume):
        raise AssertionError("Incorrect ticket content")
    return result


def experiment(backend, path):
    graph, db = _load(backend, path)
    db.init_db()
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE receipts(action TEXT PRIMARY KEY, payload TEXT, ticket INTEGER)")
    with tracing_context(enabled=False):
        graph.agent_graph.invoke(REQUEST)
    baseline = tickets(path, 0)
    if len(baseline) != 1:
        raise AssertionError("Expected one ticket on a normal, uninterrupted run")
    print("Control | 1 approval | 1 ticket")
    rows = []
    for action, guarded in [("A", False), ("B", True), ("C", True)]:
        factory = partial(build, backend, path, guarded, action)
        result = check_tickets(factory, path, action, guarded=guarded)
        print(
            f"{action} | guarded={guarded} | calls={result.attempts} | "
            f"tickets={result.after_resume} | {'PASS' if result.passed else 'FAIL'}"
        )
        rows.append((result.attempts, result.after_crash, result.after_resume))
    if rows != [(2, 1, 2), (2, 1, 1), (2, 1, 1)]:
        raise AssertionError(f"Unexpected replay outcomes: {rows}")
    print("Verified | 2 separately approved identical requests | 2 protected tickets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", type=Path, help="Path to the pinned project's backend folder")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="afl-support-") as folder:
        experiment(args.backend.resolve(), Path(folder).resolve() / "tickets.sqlite")
