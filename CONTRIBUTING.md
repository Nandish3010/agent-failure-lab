# Contributing to Agent Failure Lab

The most useful contribution is a failure someone else can reproduce. A few lines
describing what went wrong are enough to start. You can contribute without writing Python.

## Choose a starting point

- **Report a bug in the lab.** Include your OS, Python and uv versions, the command you ran,
  and the expected and actual output. An unsafe run showing `FAIL` is intentional.
- **Suggest a scenario.** Describe what the agent tried to do, what changed in the world,
  and how you would detect the mistake. For example, a checkout returned one confirmation
  but the database contained three orders.
- **Improve an existing example.** Clarify a confusing step in the [README](README.md),
  add a missing edge case, or make a timeline easier to follow.

Search open and closed issues and pull requests for similar work. If one already covers
your case, add the smallest example that shows what is different. Small fixes can go
straight to a pull request. For larger changes, an issue is a good place to compare
approaches before writing code.

Use synthetic examples. Remove credentials, customer data, private prompts and internal
URLs from logs, screenshots and test fixtures.

## Run your first experiment

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), clone the repository
or your fork, and run these commands from the project root. The project pins Python 3.13.

```sh
uv sync --locked
uv run --frozen --offline python -m agent_failure_lab --scenario retry-loop
```

The unsafe agent reaches the graph limit after eight calls. The safe agent stops after
three attempts. Both runs use the same simulated service. After setup you can run the
lab offline without model credentials.

For a first test, try a temporary outage followed by an invalid request. Paste this
into a Python session started with `uv run --frozen --offline python`.

```python
from agent_failure_lab import run_scenario

replies = ("unavailable", "invalid", "ok")
result = run_scenario("retry-loop", "safe", replies=replies)
assert result.observed == {"calls": 2, "stop": "rejected"}
```

Try changing the mode to `"unsafe"`. The third call succeeds, but the agent should
have stopped on the invalid request. A regression test can check both outcomes in
[`RetryTests`](tests/test_scenarios.py).

## Add a failure scenario

1. **Define the check first.** Name an observable outcome, such as the number of stored
   orders. Decide what should happen before running the graph. Both modes must use
   the same inputs and expectation.
2. **Build the smallest reproduction.** Use [`wrong_tool.py`](agent_failure_lab/wrong_tool.py)
   as a starting point. Give the module a `run(mode: Mode, ...)` function with defaults
   for all other inputs. Use isolated local tools and deterministic data. Disable tracing
   and put a hard limit on any loop, including the unsafe path.
3. **Compare one safeguard.** Return a [`Result`](agent_failure_lab/result.py) with
   `scenario`, `mode`, `expected`, `observed` and an ordered tuple of `events`. Read the
   observed state from the tool or graph. The lab computes `passed` by comparing the
   two dictionaries.
4. **Register the scenario.** Import the module and map a short name such as
   `"partial-write"` to its `run` function in [`_SCENARIOS`](agent_failure_lab/__init__.py).
   The CLI picks up the name automatically. Update the scenario table and totals in
   the README. For a reported issue, link the source, credit the author, and explain
   how the lab differs from the original environment. See the [payment example](reproductions/README.md).
5. **Test both sides.** Show that the unsafe default fails for the intended reason
   and the safeguard passes. Add a case where legitimate work should still succeed,
   such as a confirmed cancellation. Explain any limits of the simulation.

## Open a pull request

Create a branch from `main`, keep the change focused, and run the same checks as
[GitHub Actions](.github/workflows/test.yml) after setup.

```sh
uv run --frozen --offline python -m unittest discover -s tests -v
uv run --frozen --offline python -m agent_failure_lab --scenario all --mode safe --check
```

Push your branch and open a pull request against `main`. Give reviewers a command they
can run and the outcome they should see. Include the relevant issue if there is one.
For documentation changes, mention which instructions or examples you verified.
