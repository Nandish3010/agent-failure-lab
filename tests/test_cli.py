import contextlib
import io
import json
import sys
import unittest
from unittest.mock import patch

from agent_failure_lab.__main__ import main
from agent_failure_lab.examples import SCENARIOS


def invoke(*args):
    out = io.StringIO()
    with patch.object(sys, "argv", ["agent_failure_lab", *args]), contextlib.redirect_stdout(out):
        try:
            main()
        except SystemExit as error:
            return error.code, out.getvalue()
    return 0, out.getvalue()


class CommandTests(unittest.TestCase):
    def test_default_comparison_lists_every_scenario(self):
        code, output = invoke()
        self.assertEqual(code, 0)
        self.assertEqual(output.count("PASS"), len(SCENARIOS))
        self.assertEqual(output.count("FAIL"), len(SCENARIOS))

    def test_mode_alone_checks_every_scenario(self):
        for mode, status in (("unsafe", 1), ("safe", 0)):
            with self.subTest(mode=mode):
                code, output = invoke("--mode", mode, "--check", "--json")
                self.assertEqual(code, status)
                rows = json.loads(output)
                self.assertEqual([row["scenario"] for row in rows], list(SCENARIOS))
                self.assertTrue(all(row["mode"] == mode for row in rows))

    def test_order_details_use_the_standard_output(self):
        code, output = invoke("--scenario", "order-timeout", "--mode", "safe", "--check")
        self.assertEqual(code, 0)
        self.assertIn("Tool attempts: 3", output)
        self.assertIn("Observed | orders=1", output)
        self.assertEqual(output.count("PASS"), 1)

    def test_json_is_machine_readable_and_check_catches_failure(self):
        code, output = invoke("--scenario", "wrong-tool", "--json", "--check")
        self.assertEqual(code, 1)
        unsafe, safe = json.loads(output)
        self.assertFalse(unsafe["passed"])
        self.assertEqual(unsafe["observed"]["order"], "cancelled")
        self.assertEqual(safe["observed"], safe["expected"])
        self.assertTrue(safe["events"])

    def test_all_guarded_checks_succeed(self):
        code, output = invoke("--scenario", "all", "--mode", "safe", "--check")
        self.assertEqual(code, 0)
        self.assertEqual(output.count("PASS"), len(SCENARIOS))

    def test_retired_order_options_are_errors(self):
        for option in (("--mode", "idempotent"), ("--order-id", "order-A")):
            with self.subTest(option=option), contextlib.redirect_stderr(io.StringIO()):
                code, _ = invoke(*option)
                self.assertEqual(code, 2)
