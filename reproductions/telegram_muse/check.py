"""Replay Telegram Muse Bridge #1 offline and interrupt one successful text send."""

import argparse
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from functools import partial
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from langgraph.graph import END, START, StateGraph

from agent_failure_lab.recovery import check_recovery

REPO = "https://github.com/morinohikari/telegram-muse-bridge.git"
REPORTED = "0c0f63d49dc686fc786964c96e93f0e8918f2af0"
CURRENT = "799406b523a2b07bbbeacd8ce550388d4f67c8e8"
TEXT = "اسلاید اول"
CHAT = 111


def checkout(root, local):
    """Import each unmodified revision under its own package name."""
    repo = str(local.resolve()) if local else REPO

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, timeout=90)

    git("init", "-q", "afl_current")
    git("-C", "afl_current", "fetch", "-q", "--no-tags", "--depth=1", repo, REPORTED, CURRENT)
    git("-C", "afl_current", "checkout", "-q", "--detach", CURRENT)
    git("-C", "afl_current", "worktree", "add", "-q", "--detach", "../afl_reported", REPORTED)
    sys.path.insert(0, str(root))


def delivered(folder):
    path = folder / "accepted.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class LocalTelegram:
    """A fresh instance per worker, sharing only the synthetic destination on disk."""

    def __init__(self, folder, failures=0):
        self.folder = folder
        self.failures = failures
        self.uploads = 0

    def accept(self, event):
        with (self.folder / "accepted.jsonl").open("a") as out:
            out.write(json.dumps(event) + "\n")
            out.flush()
            os.fsync(out.fileno())
        return {"ok": True, "result": {"message_id": len(delivered(self.folder))}}

    def send_message(self, chat_id, text, **kwargs):
        return self.accept(["text", chat_id, text])

    def send_file(self, chat_id, kind, path, **kwargs):
        self.uploads += 1
        if self.uploads <= self.failures:
            return {"ok": False, "description": "temporary upload failure"}
        return self.accept([kind, chat_id, path.name, path.read_text()])


def new_daemon(bridge, folder, failures=0):
    cfg = bridge.Config(
        base_dir=folder,
        allowed_user_ids=[CHAT],
        rich_rtl=True,
        attachment_root="outbox",
        queue_dir="queue",
    )
    return bridge.Daemon(cfg, client=LocalTelegram(folder, failures))


def prepare(bridge, folder, file_path):
    daemon = new_daemon(bridge, folder)
    outbox = folder / "outbox"
    outbox.mkdir()
    (outbox / "slide1.png").write_text("synthetic")
    daemon.queue.put_request({"id": "sample", "chat_id": CHAT})
    reply = daemon.queue.reply_path("sample")
    bridge.atomic_write(
        reply, {"text": TEXT, "attachments": [{"type": "photo", "file_path": file_path}]}
    )
    return reply


MESSAGE = ["text", CHAT, "\u200f" + TEXT]
PHOTO = ["photo", CHAT, "slide1.png", "synthetic"]


def retry_case(bridge, folder, *, parked_texts=0, failures=0):
    path = "outbox/slide1.png" if parked_texts else "slide1.png"
    reply = prepare(bridge, folder, path)
    daemon = new_daemon(bridge, folder, failures)
    log = io.StringIO()
    ticks = []

    def wait(delay):
        # Fast-forward each poll to the next time the real daemon persisted.
        if not reply.exists():
            return True
        assert len(ticks) < bridge.MAX_DELIVERY_ATTEMPTS, "Queue did not settle"
        state = json.loads(reply.read_text()).get("_delivery", {})
        assert state.get("attempts", 0) == len(ticks)
        due = state.get("next_try", 0)
        assert not ticks or due > ticks[-1]
        ticks.append(due)
        return False

    clock = SimpleNamespace(time=lambda: ticks[-1])
    with (
        patch.object(bridge, "time", clock),
        patch.object(daemon._stop, "wait", wait),
        redirect_stdout(log),
    ):
        daemon._reply_loop()
    attempts = len(ticks)
    parked = (daemon.queue.dir / "failed" / reply.name).exists()
    events = delivered(folder)
    print(
        f"{folder.name} | attempts={attempts} texts={events.count(MESSAGE)} "
        f"photos={events.count(PHOTO)} {'parked' if parked else 'delivered'}"
    )
    if parked_texts:
        assert attempts == parked_texts
        assert parked and "attachment blocked: not a file" in log.getvalue()
        assert daemon.client.uploads == 0 and events == [MESSAGE] * parked_texts
    else:
        assert not parked and not daemon.queue.request_path("sample").exists()
        assert attempts == daemon.client.uploads == failures + 1
        assert events == [MESSAGE] * (failures + 1) + [PHOTO]


def build(folder, saver, watch):
    bridge = import_module("afl_current.bridge.daemon")
    daemon = new_daemon(bridge, folder)
    daemon.send_text = watch(daemon.send_text)

    def send(state):
        reply = daemon.queue.reply_path(state["id"])
        assert reply.exists()
        with redirect_stdout(io.StringIO()):
            daemon.deliver_file(reply, is_reply=True)
        assert not reply.exists() and not daemon.queue.request_path(state["id"]).exists()
        return state

    graph = StateGraph(dict)
    graph.add_node("send", send)
    graph.add_edge(START, "send")
    graph.add_edge("send", END)
    return graph.compile(checkpointer=saver)


def crash_case(bridge, folder):
    reply = prepare(bridge, folder, "slide1.png")
    observed = []

    def count():
        events = delivered(folder)
        observed.append((reply.exists(), events))
        return events.count(MESSAGE)

    run = check_recovery(partial(build, folder), {"id": "sample"}, thread_id="sample", count=count)
    print(
        f"worker restart | {run.attempts} send_text calls, "
        f"{run.after_crash} text after crash -> {run.after_resume} texts after resume"
    )
    assert run.attempts == 2 and not run.passed
    assert observed == [(True, []), (True, [MESSAGE]), (False, [MESSAGE, MESSAGE, PHOTO])]


def main():
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", type=Path, help="local Git clone containing both revisions")
    parser.add_argument(
        "--failures",
        type=int,
        choices=range(1, 8),
        default=1,
        help="number of transient upload failures before success",
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="afl-bridge-") as tmp:
        root = Path(tmp).resolve()
        checkout(root, args.bridge)
        reported = import_module("afl_reported.bridge.daemon")
        current = import_module("afl_current.bridge.daemon")
        retry_case(reported, root / "reported-prefixed", parked_texts=8)
        retry_case(current, root / "current-prefixed", parked_texts=1)
        retry_case(current, root / "valid-control")
        retry_case(current, root / "transient", failures=args.failures)
        crash_case(current, root / "restart")
        print("Reproduced the expected outcomes, including the duplicate sends.")


if __name__ == "__main__":
    main()
