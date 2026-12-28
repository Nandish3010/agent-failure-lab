# Agent Failure Lab

**One approved request should leave one ticket after a restart.** A LangGraph
worker can save a ticket, crash before the next checkpoint and repeat the write
when it resumes. Agent Failure Lab runs that sequence in two processes and checks
the destination after each one.

In a [local support-agent experiment](reproductions/recovery.md#reproduce-the-external-application-test),
the writer ran twice in both cases. The database showed the difference.

| One approval, followed by a restart | Writer calls | Saved tickets |
| --- | ---: | ---: |
| Original writer | 2 | 2 |
| Writer that reuses the approval ID | 2 | 1 |

A second approval with identical text still created a new ticket. The application
prevents duplicate writes. The lab tests whether that protection works.

## Run a recovery test

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these
commands from the repository root. The tests use temporary SQLite databases and
synthetic requests. No model credentials or external services are needed.

```sh
uv sync --locked
uv run --frozen --offline python -m unittest discover -s tests -p "test_recovery*.py" -v
```

Expect `OK`. The tests deliberately reproduce a duplicate, a replaced ticket and
an overwritten description. Each test passes when it detects the intended failure
or confirms that a protected write survived.

## Test your own workflow

Start with the [working ticket fixture](tests/test_recovery.py) and the
[integration guide](reproductions/recovery.md). Wrap one synchronous write,
supply a graph factory and count saved records for one fresh action ID.
Use a disposable destination. Workers execute your code with your permissions.

`result.assert_once()` checks for one record after the crash and one after resume.
A replacement can keep that count at one. The [ticket example](reproductions/support_tickets.py)
also compares the ID, session and description across both observations.

[Optional demos and CLI](agent_failure_lab/examples/README.md) ·
[Payment timeout reproduction](reproductions/README.md) ·
[Contributing and full test suite](CONTRIBUTING.md) ·
[MIT License](LICENSE)
