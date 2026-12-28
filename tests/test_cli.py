import contextlib
import io
import json
import sys
import unittest
from unittest.mock import patch

from agent_failure_lab import SCENARIOS
from agent_failure_lab.__main__ import main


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

    def test_legacy_order_commands(self):
        for mode, count in (("unsafe", 3), ("idempotent", 1)):
            code, output = invoke("--mode", mode, "--order-id", "order-123")
            self.assertEqual(code, 0)
            self.assertIn("logical order order-123", output)
            self.assertIn("Tool attempts: 3", output)
            self.assertIn(f"Stored orders: {count}", output)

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

    def test_incompatible_flags_are_errors(self):
        for option in (("--mode", "idempotent"), ("--order-id", "order-A")):
            with contextlib.redirect_stderr(io.StringIO()):
                code, _ = invoke("--scenario", "retry-loop", *option)
            self.assertEqual(code, 2)
