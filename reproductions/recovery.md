# One approved request, one ticket after restart

Use Agent Failure Lab to check a synchronous Python LangGraph workflow that writes
to a disposable database or service. Keep the application's validation, routing and
retry policy. The lab supplies a SQLite checkpointer, stops a worker immediately
after the watched function returns, starts a second worker and resumes the saved
thread. The parent process reads the destination after the crash and after resume.

## Run the local check

From the repository or pilot folder, install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run

```sh
uv sync --locked
uv run --frozen --offline python -m unittest discover -s tests -p "test_recovery*.py" -v
```

The test suite deliberately includes an unsafe writer. It verifies the lab catches
the duplicate. All tests should pass. The [local ticket fixture](../tests/test_recovery.py)
shows the full integration. The [identity tests](../tests/test_recovery_identity.py)
also catch a replacement and a change to the same ticket. These tests use no real account or model.

## Bring a graph

Install this package in a disposable test environment with
`uv pip install /path/to/agent-failure-lab`. It pins LangGraph 1.3.6 and
`langgraph-checkpoint-sqlite` 3.1.2. Adapt the following template to
your application. The factory lives at module level so Python can import it in a fresh
worker. A partially applied function can carry a database path and a stable action ID.
Build the graph with the supplied checkpointer and register the wrapped function at
the point where the graph normally receives the writer.

```python
from functools import partial

from agent_failure_lab.recovery import check_recovery
from myapp import build_support_graph, TicketStore

def build(db_path, checkpointer, watch):
    store = TicketStore(db_path)
    return build_support_graph(
        create_ticket=watch(store.create_ticket),
    ).compile(checkpointer=checkpointer)

def test_one_ticket(tmp_path):
    path = tmp_path / "tickets.sqlite"
    store = TicketStore(path)
    action = "approval-42"
    result = check_recovery(
        partial(build, path),
        {"authorization": action, "subject": "Display flickers"},
        thread_id=action,
        count=lambda: store.count_for(action),
    )
    result.assert_once()
```

The application provides `TicketStore` and `build_support_graph` in the template.
The observer makes three reads in order. It checks the baseline, the state after
the crash and the state after resume. Query the destination each time. Scope it
to the single approved operation. If the service lacks a correlation ID, use a fresh
test destination with no competing writers. Two separate requests may have identical
content. Share the authorization ID across retries only.

- A **passing** test has a zero baseline, one saved record at the crash and one after a completed resume. `result.attempts` counts entries to the watched function. Two attempts can be correct.
- A **failing** test has an unexpected record count. `result.assert_once()` raises an assertion with the counts before and after recovery.
- **Inconclusive** runs raise `RecoveryNotVerified` for an unreadable count, existing records, a missed crash, an unobserved first write, a missing checkpoint, an incomplete resume or a worker timeout. Leave these errors visible in CI.

The default timeout is 30 seconds per worker. Use an importable synchronous factory
and serializable inputs. Guard direct script entry with `if __name__ == "__main__":`.
The observer runs in the caller and must provide its own read timeout. Use only
trusted code and test credentials. The processes inherit the test environment and
can reach the network. A hard exit skips cleanup in the first worker.

This pilot targets one immediately visible commit and one automatic resume. It assumes
that the watched function returns only after committing. It does not model eventually
consistent reads, distributed workers or approvals that still require a human on resume.

## Check record identity

One row can hide a replacement. In the [SQLite test](../tests/test_recovery_identity.py),
`INSERT OR REPLACE` removes ticket 1 and creates ticket 2. Both reads return one row,
so the count check alone passes. The [support example](support_tickets.py) keeps the
rows from the same three reads. On protected runs it checks that the ticket ID,
session and description match across recovery. Choose stable fields for your own
workflow. Matching snapshots cannot rule out changes between observations.

## Reproduce the external application test

We used [EmbeddableAISupportAgent](https://github.com/MrityunjayNagariya/EmbeddableAISupportAgent/tree/3edfc469e4cf19f83387598e6c8af931e3162d81)
by MrityunjayNagariya. Its [graph](https://github.com/MrityunjayNagariya/EmbeddableAISupportAgent/blob/3edfc469e4cf19f83387598e6c8af931e3162d81/backend/app/graph.py)
normally runs without checkpoint recovery. Our adapter enables it for this test.
The router and ticket node run upstream code, with scripted model responses and
the upstream [SQLite ticket writer](https://github.com/MrityunjayNagariya/EmbeddableAISupportAgent/blob/3edfc469e4cf19f83387598e6c8af931e3162d81/backend/app/tickets/db.py).
This measures the effect of adding restart behavior. It makes no claim of a production incident in that project.

In a disposable checkout with no production credentials, review the pinned upstream code,
then run the adapter from the lab root. No upstream files are edited.

```sh
git clone https://github.com/MrityunjayNagariya/EmbeddableAISupportAgent.git ../afl-ticket-source
git -C ../afl-ticket-source checkout --detach 3edfc469e4cf19f83387598e6c8af931e3162d81
uv run --frozen --with google-genai==3.12.0 --with pydantic-settings==2.16.4 python -m reproductions.support_tickets ../afl-ticket-source/backend
```

| Run | Ticket calls | Newly saved tickets |
|---|---:|---:|
| Uninterrupted control | 1 | 1 |
| A · restart with the original writer | 2 | 2 |
| B · restart with the application safeguard | 2 | 1 |
| C · same content and session, new authorization | 2 | 1 |

The application safeguard in [support_tickets.py](support_tickets.py) places a receipt
and the ticket in the same transaction. Replaying the same ID returns its receipt.
The test verifies that B and C each create a distinct ticket and that each ticket
keeps its ID, session and description through restart. The intentional failure on A
is evidence of detection. The command
exits successfully only if the observed outcomes match the table.

The receipt wrapper relies on this specific SQLite writer and runs in a single-purpose
test worker. Keep the idempotency design in the application. The lab tests it.
