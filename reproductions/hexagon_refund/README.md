# One refund, two different replies after restart

What does the caller see if a worker dies after a refund commits? This test adapts
[Hexagon's two tool errors example](https://github.com/NexusFox88/hexagon-recovery-examples/blob/c5d3acc752b90f1f6f33a02e2ce18c177566609e/refunds/README.md#when-two-tool-errors-look-the-same)
using the [Recusal receipt fixture it pins](https://github.com/NexusFox88/recusal/blob/a1378d4843cf4246f2084f2e48843d4b4ac1dfa4/examples/langgraph_receipts.py).
The new fault is a worker restart during the ordinary 2,500-cent refund.

## Run it

With Git and [uv](https://docs.astral.sh/uv/) installed, run from a fresh directory.

```sh
git clone --depth 1 --branch pilot/hexagon-refund https://github.com/Nandish3010/agent-failure-lab.git
cd agent-failure-lab
uv run --locked python -m reproductions.hexagon_refund.check
```

The command downloads dependencies and runs the pinned example in a temporary
checkout. Use a disposable environment without credentials. All orders are
synthetic. No model, payment provider, PostgreSQL or Hexagon service is needed.
To reuse an existing Recusal Git repository, append
`--recusal /path/to/recusal` to the last command. It must contain commit
`a1378d4843cf4246f2084f2e48843d4b4ac1dfa4`. Local edits stay untouched.

## What to check

The [test](check.py) first checks the three existing outcomes. The normal
refund succeeds, the over-limit call is denied without a write, and the
late call commits before reporting an error. The [fixture patch](fixture.patch)
exposes the audited tool node, lets the lab wrap the refund, and allows the
second worker to reopen the test table. The amount policy and INSERT stay intact.

[Agent Failure Lab](../../agent_failure_lab/recovery.py) stops the first process
after the normal refund returns and before the tool result is checkpointed.
A new process resumes the same thread. The parent independently reads SQLite
before the run, after the crash and after resume.

| Variant | Calls through the gate | Insert attempts | Refund rows | Resumed tool reply |
| --- | ---: | ---: | --- | --- |
| Original insert | 2 | 2 | 0 → 1 → 1 | Error, duplicate order ID |
| Check order ID and cents first | 2 | 1 | 0 → 1 → 1 | Success, already refunded |

Exit 0 means both outcomes were observed, including the expected error. In both
cases the same SQLite row ID, order ID and amount survive. The comparison
also rejects a retry for 2,501 cents and lets a different order for 2,500
cents create its own refund. The read before the insert assumes a single writer.
Concurrent writers need an atomic strategy at the destination.

The command uses the lab's locked LangGraph 1.3.6 environment. The same check
also passed with the fixture's LangGraph 1.2.20 dependencies plus the SQLite
checkpointer 3.1.2 and the lab source on the Python path. This covers the local
receipt example. It makes no claim about the separate PostgreSQL worker or
Hexagon's recording and playback service.

If you try it, please share just the two reply statuses, the first confusing
step if any, and whether you would keep this assertion in your workflow.
Keep private logs and identifiers local.

Upstream fixture attribution and terms are in [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES).
