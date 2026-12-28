import unittest
from concurrent.futures import ThreadPoolExecutor

from agent_failure_lab.examples import SCENARIOS, run_scenario
from agent_failure_lab.examples.payment_resume import Ledger, replay


class PaymentReplayTests(unittest.TestCase):
    def test_resume_hides_the_first_receipt(self):
        self.assertIn("payment-resume", SCENARIOS)
        result = run_scenario("payment-resume", "unsafe")
        self.assertFalse(result.passed)
        self.assertEqual(
            result.observed, {"requests": 1, "tool_messages": 1, "receipt": 2, "payments": 2}
        )
        self.assertIn("Final response | Paid.", result.events)
        self.assertIn("Reply timed out | provider has 1 payment(s)", result.events)
        self.assertIn("Resuming checkpoint | pending node: tool_node", result.events)

    def test_same_call_and_key_reach_the_provider_twice(self):
        ledger = Ledger()
        attempts = []

        def send(invoice, amount, key):
            receipt = ledger.charge(invoice, amount, key)
            attempts.append((invoice, amount, key, receipt))
            if len(attempts) == 1:
                raise TimeoutError()
            return receipt

        result = replay("safe", ledger, send)
        self.assertEqual(attempts, [("INV-1", "100.00", "invoice-demo/call_1", 1)] * 2)
        self.assertTrue(result.passed)
        self.assertEqual(
            result.observed, {"requests": 1, "tool_messages": 1, "receipt": 1, "payments": 1}
        )
        self.assertIn("Final response | Paid.", result.events)

    def test_successful_first_reply_does_not_resume(self):
        for mode in ("safe", "unsafe"):
            with self.subTest(mode=mode):
                result = run_scenario("payment-resume", mode, lose_first_reply=False)
                self.assertTrue(result.passed)
                self.assertEqual(sum(e.startswith("Calling provider") for e in result.events), 1)
                self.assertFalse(any(e.startswith("Resuming") for e in result.events))

    def test_new_authorization_with_same_arguments_is_distinct(self):
        ledger = Ledger()
        self.assertEqual(ledger.charge("INV-1", "100.00", "A"), 1)
        self.assertEqual(ledger.charge("INV-1", "100.00", "B"), 2)
        self.assertEqual(ledger.charge("INV-1", "100.00", "A"), 1)
        self.assertEqual(len(ledger), 2)

    def test_cannot_reuse_a_key_for_a_different_amount(self):
        ledger = Ledger()
        ledger.charge("INV-1", "100.00", "A")
        with self.assertRaises(ValueError):
            ledger.charge("INV-1", "200.00", "A")
        self.assertEqual(len(ledger), 1)

    def test_simultaneous_calls_share_one_receipt(self):
        ledger = Ledger()
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(lambda _: ledger.charge("INV-1", "100.00", "A"), range(8)))
        self.assertEqual(receipts, [1] * 8)
        self.assertEqual(len(ledger), 1)
