"""Run Blood DAV #197 against a trusted candidate binary on loopback."""

import argparse
import http.client
import os
import re
import select
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from langgraph.graph import END, StateGraph

from agent_failure_lab.recovery import check_recovery

RESOURCE = "/trial.bin"
FIRST = bytes(range(256)) * 4
NEXT = b"second revision\x00\xff"
CREATE = {"If-None-Match": "*"}


@contextmanager
def server(exe, mode, drop, root):
    data = root / "data"
    data.mkdir()
    args = [exe, "--memory" if mode == "memory" else data, "--port", "0", "--log-compact"]
    if drop:
        args.append("--drop-after-put")
    with (root / "requests.log").open("wb") as log, subprocess.Popen(
        args, cwd=root, env={"HOME": str(root)}, stdout=subprocess.PIPE, stderr=log, text=True
    ) as process:
        try:
            if not select.select([process.stdout], [], [], 10)[0]:
                raise RuntimeError("Blood DAV did not announce its loopback address")
            match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/", process.stdout.readline().strip())
            if not match:
                raise RuntimeError("Expected a Blood DAV listener on 127.0.0.1")
            yield int(match.group(1))
            assert process.poll() is None, "Blood DAV exited during the trial"
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def request(port, method, body=None, headers=None, *, allow_eof=False):
    # Peek so a partial status line, reset or timeout cannot pass as a clean EOF.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, RESOURCE, body, headers or {})
        if allow_eof and conn.sock.recv(1, socket.MSG_PEEK) == b"":
            return "EOF", None, None
        with conn.getresponse() as reply:
            return reply.status, reply.getheader("ETag"), reply.read()
    finally:
        conn.close()


def readback(port, expected=FIRST):
    status, tag, body = request(port, "GET")
    if status == 404:
        return None
    assert status == 200 and body == expected, "GET did not return the expected bytes"
    assert tag and tag.startswith('"') and tag.endswith('"'), "Expected a strong ETag"
    return tag


def workflow(port, replay, root, saver, watch):
    def create():
        status, _, _ = request(port, "PUT", FIRST, CREATE, allow_eof=True)
        # Only the parent reads this evidence. The worker makes decisions from HTTP.
        with (root / "responses").open("a") as trace:
            print(status, file=trace)
        return status

    def sync(_):
        tag = None if replay else readback(port)
        if tag is None:
            status = watch(create)()  # AFL stops the first worker before this returns.
            assert replay and status == 412, "A guarded replay must be rejected"
            tag = readback(port)
        assert tag, "The original upload is missing"
        (root / "recovered-etag").write_text(tag)
        return {"etag": tag}

    graph = StateGraph(dict)
    graph.add_node("sync", sync)
    graph.set_entry_point("sync")
    graph.add_edge("sync", END)
    return graph.compile(checkpointer=saver)


def recover(port, replay, root):
    tags = []

    def count():
        tag = readback(port)
        if tag is None:
            return 0
        tags.append(tag)
        return 1

    build = partial(workflow, port, replay, root)
    result = check_recovery(build, {"start": True}, thread_id="put", count=count)
    result.assert_once()
    assert result.attempts == (2 if replay else 1)
    seen = (root / "responses").read_text().splitlines()
    assert seen == (["EOF", "412"] if replay else ["EOF"]), seen
    tag = (root / "recovered-etag").read_text()
    assert tags == [tag, tag], "The ETag changed across recovery"
    return tag, seen


def trial(exe, mode, policy):
    drop = policy != "flag off"
    replay = policy == "guarded retry"
    with tempfile.TemporaryDirectory(prefix="dav197-") as folder:
        root = Path(folder)
        with server(exe, mode, drop, root) as port:
            assert request(port, "PUT", b"reject", {"If-Match": "*"})[0] == 412
            assert readback(port) is None
            if drop:
                tag, seen = recover(port, replay, root)
            else:
                status, tag, _ = request(port, "PUT", FIRST, CREATE)
                assert status == 201 and tag
                seen = [str(status)]
            assert readback(port) == tag
            if mode == "disk":
                assert (root / "data/trial.bin").read_bytes() == FIRST
            status, updated, _ = request(port, "PUT", NEXT, {"If-Match": tag})
            assert status == 204 and updated and updated != tag
            assert readback(port, NEXT) == updated
            if mode == "disk":
                assert (root / "data/trial.bin").read_bytes() == NEXT

        # Independent connections can log out of order. Count each status
        # here and check the ordered client replies in recover().
        lines = (root / "requests.log").read_text().splitlines()
        puts = [int(line.split()[1]) for line in lines if line.startswith("PUT ")]
        expected = [412, 201, 204] + ([412] if replay else [])
        assert sorted(puts) == sorted(expected), puts
    print(f"{mode:6} | {policy:13} | rejected 412 | create {', '.join(seen):8} | "
          f"GET {len(FIRST)} bytes + ETag | update 204")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, required=True, help="Path to a trusted Blood DAV executable")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O so all checks are active")
    exe = args.server.expanduser().resolve()
    if not exe.is_file() or not os.access(exe, os.X_OK):
        parser.error(f"--server must point to an executable file: {exe}")
    with tempfile.TemporaryDirectory() as folder:
        try:
            help_text = subprocess.check_output(
                [exe, "--help"], cwd=folder, env={"HOME": folder}, stderr=subprocess.STDOUT, timeout=5
            )
        except (OSError, subprocess.SubprocessError) as error:
            parser.error(f"Could not run Blood DAV --help: {error}")
    if b"--drop-after-put" not in help_text:
        parser.error("This executable lacks --drop-after-put. Build the candidate for blood-dav#197.")
    for mode in ("memory", "disk"):
        for policy in ("flag off", "read first", "guarded retry"):
            trial(exe, mode, policy)


if __name__ == "__main__":
    main()
