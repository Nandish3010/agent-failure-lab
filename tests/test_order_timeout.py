import unittest

from agent_failure_lab.examples.orders import StoredOrder, ToolAttempt, run_experiment


class OrderTimeoutTests(unittest.TestCase):
    def test_idempotent_mode_commits_once_across_retry_and_resume(self):
        result = run_experiment("safe", "order-A")
        (run,) = result.runs

        self.assertEqual(run.attempts_before_resume, 2)
        self.assertEqual(run.pending_nodes, ("submit_order",))
        self.assertEqual(
            run.attempts,
            (
                ToolAttempt(1, inserted=True, response_lost=True),
                ToolAttempt(1, inserted=False, response_lost=True),
                ToolAttempt(1, inserted=False, response_lost=False),
            ),
        )
        self.assertEqual(run.acknowledged_order_id, 1)
        self.assertEqual(result.stored_orders, (StoredOrder(1, "order-A"),))

    def test_unsafe_mode_exposes_duplicate_writes(self):
        result = run_experiment("unsafe", "order-A")
        (run,) = result.runs

        self.assertEqual(run.attempts_before_resume, 2)
        self.assertEqual(run.pending_nodes, ("submit_order",))
        self.assertEqual(
            run.attempts,
            (
                ToolAttempt(1, inserted=True, response_lost=True),
                ToolAttempt(2, inserted=True, response_lost=True),
                ToolAttempt(3, inserted=True, response_lost=False),
            ),
        )
        self.assertEqual(run.acknowledged_order_id, 3)
        self.assertEqual(
            result.stored_orders,
            (
                StoredOrder(1, "order-A"),
                StoredOrder(2, "order-A"),
                StoredOrder(3, "order-A"),
            ),
        )

    def test_deduplication_is_scoped_to_each_logical_order(self):
        result = run_experiment("safe", "order-A", "order-B", "order-A")

        self.assertEqual(
            result.stored_orders, (StoredOrder(1, "order-A"), StoredOrder(2, "order-B"))
        )
        self.assertEqual([run.acknowledged_order_id for run in result.runs], [1, 2, 1])


if __name__ == "__main__":
    unittest.main()
