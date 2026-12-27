# Agent Failure Lab

Reproduce a failure that a successful agent response can hide. An order tool commits a write, its response times out, and an automatic retry creates a duplicate. This first scenario runs on LangGraph with a deterministic mock order service. It needs no model, API keys, or real orders.

## Run the lab

Use [uv](https://docs.astral.sh/uv/getting-started/installation/) to install the locked dependencies. The project defaults to Python 3.13.

```sh
uv sync --locked
uv run --locked --offline python -m agent_failure_lab --mode unsafe
uv run --locked --offline python -m agent_failure_lab --mode idempotent
uv run --locked --offline python -m unittest discover -s tests -v
```

Both demo modes print a timeline and exit successfully. The test suite supplies the CI assertions.

| Mode | Tool calls | Rows in the order store |
| --- | ---: | ---: |
| `unsafe` | 3 | 3 |
| `idempotent` | 3 | 1 |

In unsafe mode, every call commits a new row even though all calls carry the same logical order ID. The graph receives order #3. The first two orders already exist even though neither response reached the graph.

With idempotency enabled, the mock service uses the logical order ID as a unique key and returns the existing row on subsequent calls.

```text
idempotent mode | logical order demo-order-001
  Attempt 1 | committed order #1 | response timed out
  Attempt 2 | reused order #1 | response timed out
  Retry budget exhausted | resuming checkpoint at submit_order
  Attempt 3 | reused order #1 | response received
  Graph received order #1
Tool attempts: 3
Stored orders: 1
```

## What the test exercises

1. LangGraph calls the order node. The mock service commits the order to SQLite and then raises a simulated response timeout.
2. LangGraph's node retry policy permits two total attempts. When the second response also times out, the caller receives the error and inspects the saved checkpoint.
3. The caller resumes with `graph.invoke(None, config)` on the same thread. The pending order node runs again using the saved logical order ID.
4. The lab reads the SQLite rows independently of the attempt log. CI checks that the negative control creates duplicates, the idempotent run stores one row, and two distinct logical IDs stay distinct.

Use `run_experiment("idempotent", "order-A", "order-B")` from `agent_failure_lab` to get the structured results in a Python test. The logical order ID represents one intended order.

SQLite and the LangGraph checkpointer are both in memory. This scenario covers serial retries and same-process checkpoint resume. The timeout is injected immediately after the service handles the call, so results are deterministic and the test takes no real network round trips. It does not exercise process restarts, concurrent clients, or a live order API.
