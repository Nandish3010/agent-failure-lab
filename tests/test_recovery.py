import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from agent_failure_lab.recovery import RecoveryNotVerified, check_recovery


class ImportTests(unittest.TestCase):
    def test_recovery_does_not_import_examples(self):
        # Test discovery may have already imported the CLI in this process.
        probe = (
            "import sys, agent_failure_lab.recovery\n"
            "sys.exit('agent_failure_lab.examples' in sys.modules)"
        )
        subprocess.run([sys.executable, "-c", probe], check=True)


class Ticket(TypedDict, total=False):
    action: str
    subject: str
    reply: str


def build_tickets(db, policy, saver, watch):
    @watch
    def create_ticket(action, subject):
        key = action if policy == "protected" else None
        if policy != "noop":
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute(
                    "INSERT INTO tickets VALUES (?, ?, ?) ON CONFLICT(dedupe) DO NOTHING",
                    (action, subject, key),
                )
        return "OK"

    def issue(state):
        if policy == "hang":
            time.sleep(60)
        if policy == "skip":
            return {"reply": "OK"}
        return {"reply": create_ticket(state["action"], state["subject"])}

    graph = StateGraph(Ticket)
    graph.add_node("issue", issue)
    graph.add_edge(START, "issue")
    graph.add_edge("issue", END)
    return graph.compile(checkpointer=saver)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "support.sqlite"
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE tickets(action TEXT, subject TEXT, dedupe TEXT UNIQUE)")

    def count(self, action):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute(
                "SELECT count(*) FROM tickets WHERE action=?", (action,)
            ).fetchone()[0]

    def run_case(self, policy, action="A", **options):
        return check_recovery(
            partial(build_tickets, self.db, policy),
            {"action": action, "subject": "Delivery is late"},
            thread_id=action,
            count=lambda: self.count(action),
            **options,
        )

    def test_identical_ok_replies_cannot_mask_duplicates(self):
        result = self.run_case("unprotected")
        self.assertEqual((result.attempts, result.after_crash, result.after_resume), (2, 1, 2))
        with self.assertRaisesRegex(AssertionError, "2 after resume"):
            result.assert_once()

    def test_separate_authorizations_are_not_collapsed(self):
        for action in ("A", "B"):
            result = self.run_case("protected", action)
            result.assert_once()
            self.assertEqual(result.attempts, 2)
        self.assertEqual([self.count("A"), self.count("B")], [1, 1])
        with self.assertRaisesRegex(RecoveryNotVerified, "fresh action"):
            self.run_case("protected")

    def test_missing_fault_is_inconclusive(self):
        with self.assertRaisesRegex(RecoveryNotVerified, "crash not verified"):
            self.run_case("skip")

    def test_missing_commit_is_inconclusive(self):
        with self.assertRaisesRegex(RecoveryNotVerified, "without an observable write"):
            self.run_case("noop")

    def test_invalid_observation_cannot_pass(self):
        for count in (lambda: True, lambda: -1, lambda: None, lambda: 1 / 0):
            with self.assertRaises(RecoveryNotVerified):
                check_recovery(None, {}, thread_id="test", count=count)

    def test_timeout_terminates_the_worker(self):
        with self.assertRaisesRegex(RecoveryNotVerified, "timed out"):
            self.run_case("hang", timeout=0.15)
