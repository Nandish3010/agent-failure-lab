# Agent Failure Lab

Check what your LangGraph workflow actually saved after a worker crashed and resumed.
A ticket tool can return `OK` twice whether it saved one record or two. The recovery
test reads the destination to tell those cases apart.

## Test your own workflow

Install the local package into your test environment with `uv pip install /path/to/agent-failure-lab`.
Connect a graph factory, wrap one synchronous write and supply a read-only count
for a fresh action in a disposable store. The lab stops the worker after the write
returns and resumes the same saved thread in another process.

```python
from agent_failure_lab.recovery import check_recovery

def test_one_ticket():
    result = check_recovery(
        build, request, thread_id=approval_id,
        count=lambda: test_store.count_for(approval_id),
    )
    result.assert_once()
```

See the [integration guide](reproductions/recovery.md) for the factory signature,
isolation requirements and an [external support agent](reproductions/support_tickets.py)
we tested with local SQLite and scripted model responses. One request created two
tickets after restart. With a durable action ID, it created one. The runner executes
your application code, so use test services and keep live credentials out of the worker.

## Run the six built-in experiments

Each experiment uses the same inputs twice, first to reproduce a failure and then to check a safeguard.

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the project root. The project defaults to Python 3.13. After setup, all experiments run offline with synthetic inputs, local tools and no model keys.

```sh
uv sync --locked
uv run --locked --offline python -m agent_failure_lab
```

The default comparison should show six `FAIL` rows in unsafe mode and six `PASS` rows in safe mode. Each check compares the observed outcome to the same expectation in both modes.

| Scenario | Unsafe outcome | Safeguard and expected outcome |
| --- | --- | --- |
| `order-timeout` | A write succeeds, the reply is lost and three copies of one order exist after retries. | Reuse a logical order ID so three calls store one order. |
| [`payment-resume`](reproductions/README.md) | A single checkpoint resume produces one tool message but two payments. | The provider honors the same payment key on replay and returns the first receipt. |
| `missing-data` | The agent skips day 2 and locks in the upper limit on day 3. | Pause at the gap. After day 2 arrives, the lower limit on day 2 wins. |
| `stale-memory` | An old Bengaluru address matches more words in a restaurant query. | Use the latest version of the home city, Pune, even if updates arrived out of order. |
| `wrong-tool` | A question about the cancellation policy cancels a mock order. | Check the trusted caller's intent before dispatch. Read the policy and leave the order active. |
| `retry-loop` | A lookup keeps retrying until LangGraph interrupts it after eight calls. | Stop after three unavailable replies, immediately on invalid input, or as soon as the lookup succeeds. |

## Reproduce a reported LangGraph failure

[LangGraph #9185](https://github.com/langchain-ai/langgraph/issues/9185) describes a payment that
succeeds just before the reply times out. Compare the provider ledger with the graph history.

```sh
uv run --frozen --offline python -m agent_failure_lab --scenario payment-resume
```

The fast simulation uses one checkpoint resume and no automatic retry. To run the same graph
with a two-second timeout and a five-second reply delay, use the [local HTTP reproduction](reproductions/README.md).

## Contributing

Have you seen an agent report success while leaving the wrong state behind?
Share a small, anonymized example, improve a test, or add a scenario.
The [contributor guide](CONTRIBUTING.md) walks through a first change and the checks reviewers use.

## Inspect one failure

```sh
uv run --locked --offline python -m agent_failure_lab --scenario missing-data
```

The feed starts at `[100, None, 115]`. The task is to identify the first reading at or below 90 or at or above 110. The same graph thread then receives `[100, 85, 115]`. Compare each timeline with a clean scan of the known readings. Committing a decision early prevents the agent from correcting it when the missing 85 arrives.

Use any scenario name from the table. Add `--mode unsafe` or `--mode safe` to see one run. Add `--json` to get an array of results with events, expected and observed values, and a pass flag.

## Run regression checks

```sh
uv run --locked --offline python -m unittest discover -s tests -v
uv run --locked --offline python -m agent_failure_lab --scenario all --mode safe --check
```

By default, showing a failure is a successful demo. With `--check`, the command exits with status 1 if any selected run fails its check. The test suite also verifies that each unsafe default still reproduces the bug.

Try a transient outage in Python.

```python
from agent_failure_lab import run_scenario

result = run_scenario("retry-loop", "safe", replies=("unavailable", "ok"))
assert result.passed
assert result.observed == {"calls": 2, "stop": "success"}
```

The graphs and checkpoints run in process. Scripted replies, keyword matching and explicit versions make the failures repeatable. These experiments do not measure how often a live model makes a mistake.

## Order timeout and checkpoint resume

The original mode-only commands still run the order demo. `idempotent` is the order-specific name for safe mode. Pass `--order-id` to choose the logical order ID.

```sh
uv run --locked --offline python -m agent_failure_lab --mode unsafe
uv run --locked --offline python -m agent_failure_lab --mode idempotent
```

1. LangGraph calls the order node. The mock service commits the order to SQLite and then raises a simulated response timeout.
2. LangGraph's node retry policy permits two total attempts. When the second response also times out, the caller receives the error and inspects the saved checkpoint.
3. The caller resumes with `graph.invoke(None, config)` on the same thread. The pending order node runs again using the saved logical order ID.
4. The lab reads the SQLite rows independently of the attempt log. CI checks that the negative control creates duplicates, the idempotent run stores one row, and two distinct logical IDs stay distinct.

Use `run_experiment("idempotent", "order-A", "order-B")` from `agent_failure_lab` to get the structured results in a Python test. The logical order ID represents one intended order.

SQLite and the LangGraph checkpointer are both in memory. This scenario covers serial retries and same-process checkpoint resume. The timeout is injected immediately after the service handles the call, so results are deterministic and the test takes no real network round trips. It does not exercise process restarts, concurrent clients, or a live order API.
