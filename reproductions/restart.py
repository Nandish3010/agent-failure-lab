"""Run a local ticket writer retry, with and without a fresh LangGraph worker."""

import sqlite3
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from agent_failure_lab.recovery import check_recovery


DESCRIPTION = "The laptop display flickers when charging."


def ticket_writer(path, *, reuse_approval):
    keys = {}

    def create(approval_id, description):
        if reuse_approval:
            # The approval was issued before execution and is in the saved graph input.
            key = approval_id
        else:
            if approval_id not in keys:
                keys[approval_id] = uuid4().hex
            key = keys[approval_id]

        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "INSERT INTO tickets (approval_id, request_key, description) VALUES (?, ?, ?) "
                "ON CONFLICT(request_key) DO NOTHING",
                (approval_id, key, description),
            )
            ticket = db.execute(
                "SELECT id, approval_id, description FROM tickets WHERE request_key = ?", (key,)
            ).fetchone()
            if ticket is None or ticket[1:] != (approval_id, description):
                raise ValueError("The request key is already bound to different ticket details")

        # check_recovery stops the worker after this return. SQLite has committed by then.
        return ticket[0]

    return create


def build(path, reuse_approval, checkpointer, watch):
    create = watch(ticket_writer(path, reuse_approval=reuse_approval))

    def submit(state):
        return {**state, "ticket_id": create(state["approval_id"], state["description"])}

    graph = StateGraph(dict)
    graph.add_node("submit", submit)
    graph.add_edge(START, "submit")
    graph.add_edge("submit", END)
    return graph.compile(checkpointer=checkpointer)


def tickets(path, approval_id):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            "SELECT id, approval_id, request_key, description FROM tickets "
            "WHERE approval_id = ? ORDER BY id",
            (approval_id,),
        ).fetchall()


def check_restart(path, approval_id, *, reuse_approval):
    snapshots = []

    def count():
        rows = tickets(path, approval_id)
        snapshots.append(rows)
        return len(rows)

    result = check_recovery(
        partial(build, path, reuse_approval),
        {"approval_id": approval_id, "description": DESCRIPTION},
        thread_id=approval_id,
        count=count,
    )
    before, committed, resumed = snapshots
    expected = 1 if reuse_approval else 2
    if before or (result.attempts, result.after_crash, result.after_resume) != (2, 1, expected):
        raise AssertionError(f"Unexpected replay counts for {approval_id}: {result}")
    if resumed[:1] != committed:
        raise AssertionError(f"The original ticket changed for {approval_id}")
    if any(row[1] != approval_id or row[3] != DESCRIPTION for row in resumed):
        raise AssertionError(f"Unexpected approval or description for {approval_id}")
    if reuse_approval:
        result.assert_once()
        if resumed[0][2] != approval_id:
            raise AssertionError("The writer did not reuse the saved approval ID")
    elif resumed[0][0] == resumed[1][0] or resumed[0][2] == resumed[1][2]:
        raise AssertionError("Expected distinct tickets and request keys after restart")
    return result, resumed


def run(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE tickets (id INTEGER PRIMARY KEY, approval_id TEXT NOT NULL, "
            "request_key TEXT NOT NULL UNIQUE, description TEXT NOT NULL)"
        )

    create = ticket_writer(path, reuse_approval=False)
    first_id = create("approval-1", DESCRIPTION)
    before_retry = tickets(path, "approval-1")
    retry_id = create("approval-1", DESCRIPTION)
    after_retry = tickets(path, "approval-1")
    if first_id != retry_id or before_retry != after_retry or len(after_retry) != 1:
        raise AssertionError("The same-worker retry did not preserve one ticket")
    ticket_id, approval_id, _, description = after_retry[0]
    if (ticket_id, approval_id, description) != (first_id, "approval-1", DESCRIPTION):
        raise AssertionError("Unexpected ticket after the same-worker retry")
    print(f"Same worker retry (in-memory key): 2 calls -> {len(after_retry)} ticket", flush=True)

    memory, _ = check_restart(path, "approval-2", reuse_approval=False)
    print(f"Worker restart (in-memory key):    {memory.attempts} calls -> {memory.after_resume} tickets")

    saved, protected = check_restart(path, "approval-3", reuse_approval=True)
    print(f"Worker restart (saved approval):   {saved.attempts} calls -> {saved.after_resume} unchanged ticket")

    create = ticket_writer(path, reuse_approval=True)
    new_id = create("approval-4", DESCRIPTION)
    separate = tickets(path, "approval-4")
    if separate != [(new_id, "approval-4", "approval-4", DESCRIPTION)]:
        raise AssertionError("Unexpected ticket for the separate approval")
    if new_id == protected[0][0] or tickets(path, "approval-3") != protected:
        raise AssertionError("The separate approval did not preserve both distinct tickets")
    print(f"Separate approval, same text:      1 call  -> {len(separate)} new ticket")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="afl-restart-") as folder:
        run(Path(folder).resolve() / "tickets.sqlite")
