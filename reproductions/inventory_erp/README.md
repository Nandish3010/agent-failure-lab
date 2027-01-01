# Can a restarted approval create a second purchase order?

A local test for [falltwo's Inventory ERP issue #2](https://github.com/falltwo/AI-Risk-Based-Inventory-ERP/issues/2).
The ERP's [own tests](https://github.com/falltwo/AI-Risk-Based-Inventory-ERP/blob/70456d99e275929b082e1fcb6b6bdea648a12559/tests/test_purchase_order_approval.py#L557-L616)
already cover two direct calls. This [test](check.py) adds a LangGraph
interrupt, a worker crash and a second process resuming the same thread.
The ERP supplies the [approval gateway and receipt lookup](https://github.com/falltwo/AI-Risk-Based-Inventory-ERP/blob/70456d99e275929b082e1fcb6b6bdea648a12559/backend/tool_gateway.py#L807-L1079).

## Try it

Use Git and [uv](https://docs.astral.sh/uv/) in a disposable environment without
credentials. Start in a new directory.

```sh
git clone --depth 1 --branch pilot/inventory-erp https://github.com/Nandish3010/agent-failure-lab.git
cd agent-failure-lab
uv run --locked --with streamlit==1.58.0,pandas==3.0.3 python -m reproductions.inventory_erp.check
```

The command downloads dependencies and runs the unmodified ERP backend from
[70456d9](https://github.com/falltwo/AI-Risk-Based-Inventory-ERP/tree/70456d99e275929b082e1fcb6b6bdea648a12559).
Streamlit and pandas are backend imports. No UI, model or running ERP service
is needed. The checkout, synthetic ERP database and graph checkpoints live in
temporary directories. The test enables the ERP's network guard and disables
tracing. It runs local Python code with your permissions.

To try a different quantity, append `--qty 3` to the last command. Each
approved order should total 1,500 instead of 1,000. To use your own Git clone
as the source, append `--erp /path/to/AI-Risk-Based-Inventory-ERP`. It must
contain the pinned commit. The test leaves your files and database untouched.

## What to look for

| Action | Observed result |
| --- | --- |
| Pause at `interrupt()` | Pending approval, zero orders, lines or receipts for that operation |
| Approve A, crash, resume | Two gateway calls, one order, one line, one receipt. The retry returns the saved result. |
| Approve B with the same product, quantity and price | A separate order and receipt survive the same crash and retry. |
| Submit A's original prompt again | Same result as A, no new effect |
| Reject C in the ERP while paused, then send the old approval | Gateway returns an error. The decision stays rejected with zero orders, lines or receipts. |

Exit 0 ends with `PASS`. If you try this, did the two approvals stay distinct
and the rejection stay empty? A short reply with the outcome or the first
step that blocked you is enough. Please keep private data local.

## Where the crash happens

The test saves an interrupted thread, then copies its SQLite checkpoint into
[Agent Failure Lab](../../agent_failure_lab/recovery.py)'s empty checkpointer.
A worker resumes the prompt with a simulated decision. The lab stops that
worker as soon as `approve_action` returns, after the business commit and
before LangGraph checkpoints the result. The next worker must find the
execution node pending while the ledger already says approved. It resumes
with the same thread and approval IDs through the same gateway.

The parent reads SQLite independently before approval, after the crash and
after recovery. It compares the full approval, order, line and receipt rows,
including IDs, amount and payload digest. The test also reopens the original
paused checkpoint to replay an old decision against the current ledger.

This uses a test graph on LangGraph 1.3.6 with SQLite checkpointer 3.1.2.
It covers sequential recovery and stale decisions. It leaves failures during
checkpoint storage, concurrent resumes and the application's human approval
UI to separate tests.
