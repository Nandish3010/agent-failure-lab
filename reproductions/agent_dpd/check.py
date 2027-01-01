"""Retry agent-dpd #82's add_node after a missed reply and after worker loss."""

import argparse
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from langgraph.graph import END, START, StateGraph

from agent_failure_lab.recovery import check_recovery

REPO = "https://github.com/o3co/agent-dpd.git"
REPORTED = "d1753ff39fcc546d379fa3b37036e05f00457e3d"
CURRENT = "dd2f8b4badab5be47c5f59170b2cbfdfb61db95f"


def call(tool, db, args):
    from dpd_mcp_server.ids import new_id
    from dpd_mcp_server.storage import Storage

    return tool(
        storage=Storage.open(str(db)),
        arguments=args.copy(),
        now=datetime.now(UTC).isoformat(),
        new_id=new_id,
    )


def evidence(db, token):
    from dpd_mcp_server import tools

    session = call(tools.start_session, db, {})["session_id"]
    root = call(tools.spawn_root, db, {"session_id": session, "topic": "Audit"})["root"]
    args = {
        "session_id": session,
        "parent_id": root["id"],
        "type": "evidence",
        "text": "Check passed",
    }
    if token:
        args["client_token"] = "request-1"
    return args


def saved(db, args):
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "SELECT id, parent_id, type, text FROM nodes WHERE session_id = ?",
            (args["session_id"],),
        ).fetchall()
    assert all(row[1:] == (args["parent_id"], args["type"], args["text"]) for row in rows)
    return {row[0] for row in rows}


def build(db, saver, watch):
    sys.dont_write_bytecode = True  # Leave a local DPD checkout untouched in each worker.
    from dpd_mcp_server.tools import add_node

    write = watch(add_node)

    def send(args):
        node = call(write, db, args)["node"]
        db.with_suffix(".reply").write_text(node["id"])
        return args

    graph = StateGraph(dict)
    graph.add_node("send", send)
    graph.add_edge(START, "send")
    graph.add_edge("send", END)
    return graph.compile(checkpointer=saver)


def check(db, token):
    from dpd_mcp_server.tools import add_node

    def send(args):
        return call(add_node, db, args)["node"]["id"]

    control = evidence(db, token)
    first = send(control)
    assert saved(db, control) == {first}
    second = send({**control, "client_token": "request-2"} if token else control)
    assert second != first and saved(db, control) == {first, second}
    print("control | 1 node after one call, 2 after a separate same-text request")

    retry = evidence(db, token)
    original = send(retry)  # Only the observer gets the first ID before the retry.
    assert saved(db, retry) == {original}
    repeated = send(retry)
    direct = saved(db, retry)
    assert direct == {original, repeated} and direct.isdisjoint({first, second})
    print(f"missed reply | 2 calls, 1 -> {len(direct)} nodes")

    restart = evidence(db, token)
    observed = []
    reply = db.with_suffix(".reply")

    def count():
        assert reply.exists() == (len(observed) == 2)
        observed.append(saved(db, restart))
        return len(observed[-1])

    run = check_recovery(partial(build, db), restart, thread_id="dpd-82", count=count)
    before, crashed, resumed = observed
    assert run.attempts == 2 and not before and len(crashed) == 1
    accepted = reply.read_text()
    assert resumed == crashed | {accepted} and resumed.isdisjoint(direct | {first, second})
    assert saved(db, retry) == direct and saved(db, control) == {first, second}
    print(
        f"worker restart | {run.attempts} calls, 0 -> {run.after_crash} -> {run.after_resume} nodes"
    )
    if token:
        assert repeated == original and accepted in crashed, "#82 expected the original ID on retry"
        run.assert_once()
    else:
        assert repeated != original and accepted not in crashed and not run.passed


def main():
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="trusted local agent-dpd checkout")
    parser.add_argument(
        "--require-once", action="store_true", help="test the proposed client_token"
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="afl-dpd-") as tmp:
        root = Path(tmp)
        if args.source:
            plugin = args.source.resolve() / "packaging/claude-code"
            src = plugin / "core/server/src"
            if not (src / "dpd_mcp_server/tools.py").is_file():
                parser.error("expected an agent-dpd repository root")
            manifest = json.loads((plugin / ".claude-plugin/plugin.json").read_text())
            print(f"agent-dpd {manifest['version']} | client_token={args.require_once}")
            sys.dont_write_bytecode = True
            sys.path.insert(0, str(src))
            check(root / "graph.sqlite", args.require_once)
            return

        revisions = [CURRENT] if args.require_once else [REPORTED, CURRENT]

        def git(*cmd):
            subprocess.run(["git", *cmd], cwd=root, check=True, timeout=90)

        git("init", "-q")
        git("fetch", "-q", "--no-tags", "--depth=1", REPO, *revisions)
        for ref in revisions:
            git("checkout", "-q", "--detach", ref)
            # Each version needs its own import cache, including the spawned workers.
            cmd = [sys.executable, "-B", "-m", __spec__.name, "--source", str(root)]
            if args.require_once:
                cmd.append("--require-once")
            subprocess.run(cmd, check=True, timeout=90)


if __name__ == "__main__":
    main()
