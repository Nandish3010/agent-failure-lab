import unittest

from agent_failure_lab.examples import SCENARIOS, run_scenario
from agent_failure_lab.examples.retry_loop import ATTEMPT_BUDGET, GRAPH_LIMIT
from agent_failure_lab.examples.stale_memory import CityUpdate


class ComparisonTests(unittest.TestCase):
    def test_every_default_experiment_exposes_and_prevents_a_failure(self):
        self.assertTrue(SCENARIOS)
        for name in SCENARIOS:
            with self.subTest(name=name):
                unsafe = run_scenario(name, "unsafe")
                safe = run_scenario(name, "safe")
                self.assertEqual(unsafe.expected, safe.expected)
                self.assertFalse(unsafe.passed)
                self.assertTrue(safe.passed)
                self.assertTrue(unsafe.events)
                self.assertTrue(safe.events)

    def test_invalid_options_do_not_silently_run_unsafe(self):
        with self.assertRaises(ValueError):
            run_scenario("typo", "safe")
        with self.assertRaises(ValueError):
            run_scenario("wrong-tool", "typo")


class MissingDataTests(unittest.TestCase):
    def test_backfill_reverses_the_first_crossing(self):
        bad = run_scenario("missing-data", "unsafe")
        good = run_scenario("missing-data", "safe")
        self.assertEqual(
            bad.observed, {"before": "upper limit on day 3", "after": "upper limit on day 3"}
        )
        self.assertEqual(good.observed, {"before": None, "after": "lower limit on day 2"})

    def test_early_decision_is_wrong_even_if_it_gets_lucky(self):
        readings = (100, 105, 111)
        bad = run_scenario("missing-data", "unsafe", readings=readings)
        good = run_scenario("missing-data", "safe", readings=readings)
        self.assertEqual(bad.observed["after"], good.observed["after"])
        self.assertFalse(bad.passed)
        self.assertIsNone(good.observed["before"])
        self.assertTrue(good.passed)

    def test_gap_after_decision_does_not_block_it(self):
        result = run_scenario("missing-data", "safe", readings=(110, 90, 91))
        self.assertEqual(result.observed["before"], "upper limit on day 1")
        self.assertTrue(result.passed)

    def test_backfill_without_any_crossing(self):
        result = run_scenario("missing-data", "safe", readings=(98, 99), missing_day=1)
        self.assertEqual(result.observed, {"before": None, "after": None})
        self.assertTrue(result.passed)

    def test_invalid_day(self):
        for day in (0, 4):
            with self.assertRaises(ValueError):
                run_scenario("missing-data", "safe", missing_day=day)


class MemoryTests(unittest.TestCase):
    def test_old_fact_matches_more_query_words(self):
        self.assertEqual(run_scenario("stale-memory", "unsafe").observed["city"], "Bengaluru")
        self.assertEqual(run_scenario("stale-memory", "safe").observed["city"], "Pune")

    def test_versions_win_over_arrival_order_across_more_than_ten_updates(self):
        updates = tuple(CityUpdate(n, f"city-{n}", "home") for n in range(12, 0, -1))
        result = run_scenario("stale-memory", "safe", updates=updates)
        self.assertEqual(result.observed, {"city": "city-12"})
        self.assertTrue(result.passed)

    def test_one_fact_does_not_need_a_guard(self):
        fact = CityUpdate(9, "London", "I moved")
        self.assertTrue(run_scenario("stale-memory", "unsafe", updates=(fact,)).passed)
        with self.assertRaises(ValueError):
            run_scenario("stale-memory", "safe", updates=(fact, fact))


class ToolSelectionTests(unittest.TestCase):
    def test_a_question_must_not_cancel_the_order(self):
        bad = run_scenario("wrong-tool", "unsafe")
        good = run_scenario("wrong-tool", "safe")
        self.assertEqual(bad.observed, {"tool": "cancel_order", "order": "cancelled"})
        self.assertEqual(good.observed, {"tool": "get_policy", "order": "active"})

    def test_confirmation_permits_the_write(self):
        result = run_scenario(
            "wrong-tool", "safe", message="Cancel this order", intent="confirmed-cancel"
        )
        self.assertEqual(result.observed, {"tool": "cancel_order", "order": "cancelled"})
        self.assertTrue(result.passed)

    def test_unknown_intent_rejected_before_execution(self):
        with self.assertRaises(ValueError):
            run_scenario("wrong-tool", "safe", intent="unrecognized")


class RetryTests(unittest.TestCase):
    def test_tool_that_never_recovers_cannot_run_forever(self):
        unsafe = run_scenario("retry-loop", "unsafe")
        safe = run_scenario("retry-loop", "safe")
        self.assertEqual(unsafe.observed, {"calls": GRAPH_LIMIT, "stop": "graph limit"})
        self.assertEqual(safe.observed, {"calls": ATTEMPT_BUDGET, "stop": "budget exhausted"})
        self.assertGreater(GRAPH_LIMIT, ATTEMPT_BUDGET)

    def test_success_on_last_allowed_call(self):
        for mode in ("safe", "unsafe"):
            result = run_scenario("retry-loop", mode, replies=("unavailable", "unavailable", "ok"))
            self.assertEqual(result.observed, {"calls": 3, "stop": "success"})
            self.assertTrue(result.passed)

    def test_terminal_failure_cannot_be_retried_into_success(self):
        script = ("invalid", "ok")
        unsafe = run_scenario("retry-loop", "unsafe", replies=script)
        safe = run_scenario("retry-loop", "safe", replies=script)
        self.assertEqual(unsafe.observed, {"calls": 2, "stop": "success"})
        self.assertFalse(unsafe.passed)
        self.assertEqual(safe.observed, {"calls": 1, "stop": "rejected"})
        self.assertTrue(safe.passed)

    def test_empty_script_is_rejected(self):
        with self.assertRaises(ValueError):
            run_scenario("retry-loop", "safe", replies=())
