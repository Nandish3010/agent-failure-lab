"""Exercise the README command's Python entry point with spawned workers."""

import subprocess
import sys
import unittest
from pathlib import Path


class RestartDemoTests(unittest.TestCase):
    def test_entry_point_reports_all_four_outcomes(self):
        completed = subprocess.run(
            [sys.executable, "-m", "reproductions.restart"],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=150,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            completed.stdout.splitlines(),
            [
                "Same worker retry (in-memory key): 2 calls -> 1 ticket",
                "Worker restart (in-memory key):    2 calls -> 2 tickets",
                "Worker restart (saved approval):   2 calls -> 1 unchanged ticket",
                "Separate approval, same text:      1 call  -> 1 new ticket",
            ],
        )
