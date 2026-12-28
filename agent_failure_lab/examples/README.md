# Optional LangGraph examples

These examples run in process with synthetic data. The [recovery tests](../../README.md#run-a-recovery-test)
exercise an actual worker restart. Run these commands from the repository root after
`uv sync --locked`.

```sh
uv run --frozen --offline python -m agent_failure_lab
uv run --frozen --offline python -m agent_failure_lab --mode safe --check
uv run --frozen --offline python -m agent_failure_lab --scenario order-timeout --mode safe
```

The first command compares both variants of every example. Each unsafe default
should show `FAIL` and each safe default should show `PASS`. The second command
checks all safe variants. The third prints one order timeline.

| Scenario | What goes wrong | Expected safeguard |
| --- | --- | --- |
| `order-timeout` | Two replies time out after commit. A retry and a resume leave three orders. | Reuse the logical order ID and check the SQLite rows. |
| [`payment-resume`](../../reproductions/README.md) | One saved tool message hides two payments. | Reuse the key and return the original receipt. |
| `missing-data` | A gap on day 2 hides an earlier threshold crossing. | Wait for the missing reading before finalizing. |
| `stale-memory` | An old address matches more query words. | Retrieve the latest version even if updates arrive out of order. |
| `wrong-tool` | A policy question triggers a cancellation. | Check the permitted action before dispatch. |
| `retry-loop` | The agent retries until the graph stops it. | Stop on success, invalid input or the third failed attempt. |

`--scenario` defaults to `all` in every mode. Use `--mode compare` (default),
`safe` or `unsafe`. Add `--json` for events and outcomes. Without `--check` a
demonstrated failure is a successful run. With it, any failed check exits with code 1.

## Python examples

Use the examples package for scripted replies and the order module for custom
order IDs. The recovery checker imports neither.

```python
from agent_failure_lab.examples import run_scenario
from agent_failure_lab.examples.orders import run_experiment

lookup = run_scenario("retry-loop", "safe", replies=("unavailable", "ok"))
assert lookup.observed == {"calls": 2, "stop": "success"}

orders = run_experiment("safe", "A", "B", "A")
assert [run.acknowledged_order_id for run in orders.runs] == [1, 2, 1]
```
