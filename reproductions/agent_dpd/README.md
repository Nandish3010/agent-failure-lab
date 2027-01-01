# Can retrying `add_node` duplicate the evidence?

[y1o1 reported two evidence nodes after a delayed tool reply](https://github.com/o3co/agent-dpd/issues/82).
This [check](check.py) calls the real [DPD handler](https://github.com/o3co/agent-dpd/blob/dd2f8b4badab5be47c5f59170b2cbfdfb61db95f/packaging/claude-code/core/server/src/dpd_mcp_server/tools.py#L77-L141)
and reads the saved nodes independently from a temporary SQLite database.

## Run with Git and uv

In a disposable environment without credentials, run

```sh
git clone --depth 1 --branch pilot/agent-dpd https://github.com/Nandish3010/agent-failure-lab.git
cd agent-failure-lab
uv run --locked python -m reproductions.agent_dpd.check
```

The command fetches the source for [0.10.2](https://github.com/o3co/agent-dpd/tree/d1753ff39fcc546d379fa3b37036e05f00457e3d)
(the reported plugin version) and [0.13.0](https://github.com/o3co/agent-dpd/tree/dd2f8b4badab5be47c5f59170b2cbfdfb61db95f).
It succeeds when it reproduces these results on both revisions.

| Case | Saved evidence nodes in one session |
| --- | --- |
| One request, then a second intentional request with identical text | 1 → 2 |
| Caller misses the reply and repeats the same arguments | 1 → 2 |
| Agent Failure Lab stops the worker after the write and resumes it | 0 → 1 → 2 |

Both retries leave the original row intact and return a new ID for identical
evidence under the same parent. Matching on text alone would also suppress
the intentional second request.

The first retry ignores a successful result and repeats the call directly.
The worker test separately interrupts a LangGraph test driver after
`add_node` returns and before the caller records the ID. All writes are local
and synthetic. Neither case runs Claude, simulates transport timing or tests
concurrent writes.

## Check a proposed fix

Run against a trusted local checkout, including uncommitted edits, with

```sh
uv run --locked python -m reproductions.agent_dpd.check --source /path/to/agent-dpd --require-once
```

`--require-once` passes the proposed `client_token` directly to the handler.
Both retries must return the first ID and leave one row. A different token
with the same text must create a second node. Another session reusing the
first token must get its own node. The check does not test the MCP input schema.

With `--require-once` alone the check fetches unmodified 0.13.0, which ignores
the token and fails with `#82 expected the original ID on retry`. With
`--source`, it skips the download and runs your local code. Omit
`--require-once` to check the original behavior without a token.
