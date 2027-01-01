"""Replay Cal-ITP #5902 against a disposable inbox, including a real worker exit."""

import argparse
import hashlib
import json
import logging
import os
import sys
from functools import partial
from pathlib import Path
from runpy import run_path
from smtplib import SMTPServerDisconnected
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import urlopen

from langgraph.graph import END, START, StateGraph

from agent_failure_lab.recovery import check_recovery

PIN = "1a088c4e1ae92054d66100333b8965727f82a64c"
FILE = "airflow/plugins/operators/airtable_issues_email_operator.py"
SHA256 = "62c75c5957efaa27e17ca82b7c50347651ba0ad04b9011c81cd6a26c249ac65b"
TICKETS = "ticket@example.invalid"
SUMMARY = ["summary@example.invalid"]
SIZE = 25


def prepare(root, source):
    if source:
        data = (source / FILE).read_bytes()
    else:
        url = f"https://raw.githubusercontent.com/cal-itp/data-infra/{PIN}/{FILE}"
        with urlopen(url, timeout=30) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError(f"Expected the unmodified operator from {PIN}")
    (root / "operator.py").write_bytes(data)


def messages(box):
    return [json.loads(line) for line in box.read_text().splitlines()] if box.exists() else []


class LocalBaseOperator:
    log = logging.getLogger(__name__)


def execute(box, *, fail_at=None, watch=None):
    """Run a fresh operator with the same input rows and a local send_email."""

    def accept(event):
        with box.open("a") as out:
            out.write(json.dumps(event) + "\n")
            out.flush()
            os.fsync(out.fileno())

    watched = watch(accept) if watch else accept
    position = 0

    def send_email(*, to, subject, html_content):
        nonlocal position
        position += 1
        if position == fail_at:
            raise SMTPServerDisconnected("Synthetic read timeout before acceptance")
        write = watched if subject == "Feed 16 - Expired" else accept
        write([to, subject, html_content])

    imports = {
        "airflow.models": SimpleNamespace(BaseOperator=LocalBaseOperator),
        "airflow.models.taskinstance": SimpleNamespace(Context=dict),
        "airflow.utils.email": SimpleNamespace(send_email=send_email),
    }
    with patch.dict(sys.modules, imports):
        operator = run_path(str(box.parent / "operator.py"))["AirtableIssuesEmailOperator"]

    rows = [
        {
            "issue_number": f"Issue {i}",
            "gtfs_dataset_name": f"Feed {i}",
            "organization_name": f"Agency {i}",
            "expiration_status": "Expired",
        }
        for i in range(1, SIZE + 1)
    ]
    task = operator(
        to_emails=SUMMARY,
        expiring_update_result={},
        rt_update_result={},
        expiring_create_result={"email_rows": rows},
    )
    with patch.dict(os.environ, HUBSPOT_NOTIFICATION_EMAIL=TICKETS):
        result = task.execute(context={})
    assert result["email_sent"] and result["created_count"] == SIZE


def observe(label, box):
    events = messages(box)
    subjects = [subject for to, subject, _ in events if to == TICKETS]
    summaries = sum(to == SUMMARY for to, _, _ in events)
    print(f"{label} | accepted={len(subjects)} distinct={len(set(subjects))} summaries={summaries}")
    return events


def baseline(root):
    box = root / "clean"
    execute(box)
    events = observe("No fault", box)
    assert len(events) == SIZE + 1 and events[-1][0] == SUMMARY
    for i, (to, subject, body) in enumerate(events[:-1], 1):
        assert to == TICKETS and subject == f"Feed {i} - Expired"
        assert f"Agency {i}." in body and f"<td>Issue {i}</td>" in events[-1][2]
    return events


def retry_case(root, clean, fail_at, failures):
    """Replay the operator explicitly. No scheduler or SMTP server is running."""
    label = "Summary" if fail_at == SIZE + 1 else f"Notification {fail_at}"
    box = root / label
    prefix = clean[: fail_at - 1]
    for attempt in range(1, failures + 1):
        try:
            execute(box, fail_at=fail_at)
        except SMTPServerDisconnected:
            assert observe(f"{label} failed, attempt {attempt}", box) == prefix * attempt
        else:
            raise AssertionError(f"Expected {label} to fail")
    execute(box)
    assert observe(f"{label}, full replay", box) == prefix * failures + clean


def build(box, saver, watch):
    def send(state):
        execute(box, watch=watch)
        return state

    graph = StateGraph(dict)
    graph.add_node("send", send)
    graph.add_edge(START, "send")
    graph.add_edge("send", END)
    return graph.compile(checkpointer=saver)


def crash_case(root, clean):
    box = root / "restart"
    snapshots = []

    def count():
        events = messages(box)
        snapshots.append(events)
        return events.count(clean[15])  # Count only the watched notification.

    run = check_recovery(partial(build, box), {"batch": 1}, thread_id="batch", count=count)
    assert snapshots == [[], clean[:16], clean[:16] + clean]
    assert (run.attempts, run.after_crash, run.after_resume) == (2, 1, 2)
    observe("Restart after 16 accepted, notification 16 accepted twice", box)


def main():
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, help="local data-infra checkout at the pinned revision"
    )
    parser.add_argument(
        "--fail-at", type=int, choices=range(1, SIZE + 1), metavar="1..25", default=17
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="afl-cal-itp-") as tmp:
        root = Path(tmp)
        prepare(root, args.source)
        clean = baseline(root)
        retry_case(root, clean, fail_at=args.fail_at, failures=2)
        retry_case(root, clean, fail_at=SIZE + 1, failures=1)
        crash_case(root, clean)


if __name__ == "__main__":
    main()
