"""Keep the support example honest even when the row count stays at one."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from functools import partial
from pathlib import Path

from langgraph.graph import END, START, StateGraph

from reproductions.support_tickets import check_tickets, tickets


def build(path, sql, saver, watch):
    @watch
    def issue(request):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(sql, (request["session_id"], request["user_message"]))
        return request

    graph = StateGraph(dict)
    graph.add_node("issue", issue)
    graph.add_edge(START, "issue")
    graph.add_edge("issue", END)
    return graph.compile(checkpointer=saver)


class TicketIdentityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "tickets.db"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                "CREATE TABLE tickets(id INTEGER PRIMARY KEY, session_id TEXT, "
                "description TEXT, action TEXT UNIQUE)"
            )

    def run_writer(self, insert, on_conflict=""):
        sql = f"{insert} INTO tickets VALUES (NULL, ?, ?, 'A') {on_conflict}"
        factory = partial(build, self.db, sql)
        return check_tickets(factory, self.db, "A", guarded=True)

    def test_same_ticket_survives(self):
        result = self.run_writer("INSERT OR IGNORE")
        self.assertEqual((result.attempts, result.after_crash, result.after_resume), (2, 1, 1))

    def test_one_row_can_hide_a_replaced_ticket(self):
        with self.assertRaisesRegex(AssertionError, "ticket ID or content changed"):
            self.run_writer("INSERT OR REPLACE")
        self.assertEqual([row[0] for row in tickets(self.db, 0)], [2])

    def test_same_id_can_hide_an_overwritten_description(self):
        with self.assertRaisesRegex(AssertionError, "ticket ID or content changed"):
            self.run_writer("INSERT", "ON CONFLICT(action) DO UPDATE SET description = 'changed'")
