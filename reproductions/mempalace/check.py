"""Reproduce MemPalace #876 at the Stop hook, then test a separate restart."""

import argparse
import json
import os
import subprocess
import sys
from contextlib import closing, contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from agent_failure_lab.recovery import check_recovery

UPSTREAM = "https://github.com/techempower-org/mempalace.git"
REVISION = "0bd02afc2e35522f7731219ba697dfa9a56b15b2"


def checkout(source):
    def git(*args):
        subprocess.run(["git", *args], cwd=source, check=True, timeout=120)

    source.mkdir()
    git("init", "-q")
    git("fetch", "-q", "--depth=1", "--no-tags", UPSTREAM, REVISION)
    git("checkout", "-q", "--detach", REVISION)


@contextmanager
def collection(folder):
    import chromadb
    from chromadb.config import Settings

    settings = Settings(anonymized_telemetry=False)
    with closing(chromadb.PersistentClient(path=str(folder / "db"), settings=settings)) as client:
        yield client.get_or_create_collection("checkpoint", embedding_function=None)


def rows(folder):
    """Reopen the destination outside the hook, with no read fault."""
    if not (folder / "db").exists():
        return {}
    with collection(folder) as col:
        saved = col.get(include=["documents"])
    return dict(zip(saved["ids"], saved["documents"], strict=True))


class TestCollection:
    """Supply offline vectors and fail only the first read after add."""

    def __init__(self, col, fault):
        self.col = col
        self.reads_may_lag_writes = fault == "lag"
        self.fault = fault

    def add(self, **kwargs):
        self.col.add(**kwargs, embeddings=[[1.0, 0.0]])

    def get(self, **kwargs):
        fault, self.fault = self.fault, None
        if fault == "timeout":
            raise TimeoutError("synthetic diary read timeout")
        if fault == "lag":
            return {"ids": [], "metadatas": []}
        return self.col.get(**kwargs)


def transcript(folder, count):
    with (folder / "session.jsonl").open("w", encoding="utf-8") as out:
        for i in range(count):
            message = {"role": "user", "content": f"Synthetic diary message {i}"}
            print(json.dumps({"message": message}), file=out)


def marker(folder):
    path = folder / "state" / "session_last_save"
    return int(path.read_text()) if path.exists() else 0


def stop(folder, fault=None, watch=lambda fn: fn):
    from mempalace import hooks_cli as hooks
    from mempalace import mcp_server as server

    write = server.tool_diary_write
    replies = []

    @watch
    def record(**kwargs):
        reply = write(**kwargs)
        if not fault and not reply.get("success"):
            raise AssertionError("Expected a confirmed diary write")
        replies.append(reply)
        return reply

    data = {"session_id": "session", "transcript_path": str(folder / "session.jsonl")}
    # Keep the real threshold, routing, hook, diary writer and save-marker code.
    # Disable unrelated background mining and keep all state inside this case.
    with (
        collection(folder) as col,
        patch.object(server, "_get_collection", return_value=TestCollection(col, fault)),
        patch.object(server, "tool_diary_write", record),
        patch.object(hooks, "STATE_DIR", folder / "state"),
        patch.object(hooks, "_ingest_transcript"),
        patch.object(hooks, "_maybe_auto_ingest"),
        patch.object(hooks, "_output"),
        patch.object(server, "logger"),
    ):
        hooks.hook_stop(data, "claude-code")
    return replies


def retry(folder, fault, count, *, extra=0):
    folder.mkdir()
    transcript(folder, count)
    (reply,) = stop(folder, fault)
    first = rows(folder)
    assert len(first) == 1 and reply["entry_id"] in first
    before = marker(folder)
    if fault:
        assert not reply["success"] and reply["error_class"] == "DiaryReadBackFailed"
        assert before == 0
    else:
        assert reply["success"] and before == count
    if extra:
        transcript(folder, count + extra)
    stop(folder)
    second = rows(folder)
    assert marker(folder) == count + extra and first.items() <= second.items()
    distinct = len(set(second.values()))
    assert distinct == (2 if extra else 1), "Unexpected checkpoint content"
    print(
        f"{folder.name}: rows 0 -> 1 -> {len(second)}, distinct texts {distinct}, "
        f"marker {before} -> {marker(folder)}",
        flush=True,
    )
    if not fault:
        assert second == first
        transcript(folder, count * 2)
        stop(folder)
        later = rows(folder)
        assert marker(folder) == 2 * count and len(later) == 2
        assert first.items() <= later.items() and len(set(later.values())) == 2
        print("new messages: second checkpoint saved")
    return len(second)


def build(folder, saver, watch):
    def checkpoint(state):
        (reply,) = stop(folder, watch=watch)
        assert reply["success"]
        return state

    graph = StateGraph(dict)
    graph.add_node("checkpoint", checkpoint)
    graph.add_edge(START, "checkpoint")
    graph.add_edge("checkpoint", END)
    return graph.compile(checkpointer=saver)


def crash(folder, count):
    folder.mkdir()
    transcript(folder, count)
    seen = []

    def observe():
        seen.append((rows(folder), marker(folder)))
        return len(seen[-1][0])

    run = check_recovery(
        partial(build, folder), {"stop": 1}, thread_id="session", count=observe, timeout=90
    )
    (initial, _), (first, before), (second, after) = seen
    assert not initial and len(first) == 1 and before == 0 and after == count
    assert first.items() <= second.items() and len(set(second.values())) == 1
    print(
        f"worker restart: {run.attempts} calls, rows 0 -> 1 -> {len(second)}, "
        f"marker {before} -> {after}"
    )
    return run


def main():
    if not __debug__:
        raise RuntimeError("Enable Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="use this trusted local MemPalace source tree")
    parser.add_argument("--require-once", action="store_true", help="fail on either #876 duplicate")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="afl-diary-") as tmp:
        folder = Path(tmp).resolve()
        source = args.source.resolve() if args.source else folder / "source"
        if not args.source:
            checkout(source)
        if not (source / "mempalace/hooks_cli.py").is_file():
            parser.error("expected the MemPalace repository root")
        sys.path.insert(0, str(source))
        home = folder / "home"
        (home / ".mempalace").mkdir(parents=True)
        env = {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "PATH": os.environ.get("PATH", ""),
            "ANONYMIZED_TELEMETRY": "FALSE",
            "HF_HUB_OFFLINE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        sys.dont_write_bytecode = True
        with patch.dict(os.environ, env, clear=True), tracing_context(enabled=False):
            from mempalace.hooks_cli import SAVE_INTERVAL

            retry(folder / "normal", None, SAVE_INTERVAL)
            sizes = [retry(folder / fault, fault, SAVE_INTERVAL) for fault in ("timeout", "lag")]
            if args.require_once:
                assert sizes == [1, 1], f"#876 expected one row per case, got {sizes}"
                return
            assert sizes == [2, 2], f"Expected #876 at the pinned revision, got {sizes}"
            assert retry(folder / "timeout+new-message", "timeout", SAVE_INTERVAL, extra=1) == 2
            run = crash(folder / "restart", SAVE_INTERVAL)
            assert run.attempts == 2 and run.after_resume == 2
            print("Reproduced both #876 duplicates and the separate worker-restart duplicate.")


if __name__ == "__main__":
    main()
