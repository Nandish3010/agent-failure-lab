# Agent Failure Lab

**A retry test can pass and still leave two tickets after a restart.** Agent
Failure Lab stops a LangGraph worker after it saves a ticket, before it can
checkpoint the result. A fresh worker resumes the run. The lab reads the ticket
database after each worker to see what changed.

[Watch the 60-second demo](#video-demo)

## Run a recovery test

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), clone this
repository, and run this command from the `agent-failure-lab` folder. The demo uses
synthetic ticket data and temporary SQLite files. It runs without model credentials.

```sh
uv run --locked python -m reproductions.restart
```

The demo verifies these four outcomes before exiting successfully.

```text
Same worker retry (in-memory key): 2 calls -> 1 ticket
Worker restart (in-memory key):    2 calls -> 2 tickets
Worker restart (saved approval):   2 calls -> 1 unchanged ticket
Separate approval, same text:      1 call  -> 1 new ticket
```

Restarting the worker erases the request key it held in memory. With the saved
approval ID as a unique key, SQLite recognizes the retry and keeps the original ticket.

The [recovery test suite](reproductions/recovery.md#run-the-local-check) also
checks for a replacement ticket and an overwritten description.

## Video demo

[![Watch the 60-second demo of how an ordinary retry saves one ticket and a restart saves two](docs/demo.jpg)](https://raw.githubusercontent.com/Nandish3010/agent-failure-lab/main/docs/demo.mp4)

[Play or download the MP4](https://raw.githubusercontent.com/Nandish3010/agent-failure-lab/main/docs/demo.mp4) ·
[Captions](docs/demo.vtt)

## Run the purchase order reconciliation demo

In the [reconciliation demo](reproductions/reconciliation.py), a buyer approves
100 simulated purchase orders, then withdraws approval as the supplier accepts
order 30. Deduplication prevents a repeat of order 30 after restart but still
allows orders 31–100. Checking authorization before placing new orders stops
those later orders.

```sh
uv run --locked python -m reproductions.reconciliation
```

The read-only report reviews supplier records from order 30 back to order 1.
It leaves missing or conflicting evidence unresolved. Any corrective
action requires separate authorization.

## Can a missing order still arrive?

In the [late order demo](reproductions/late_order.py), the shop saves request A
in its queue. The worker crashes before it checkpoints the reply. On restart,
three lookups find no order. The queued request can still create one.

```sh
uv run --locked python -m reproductions.late_order
```

The unsafe retry places B immediately. When A runs later, the demo expects
**two orders**. The other cases check when a replacement is safe.

- Empty lookups or a cancellation request leave A unresolved.
- If the writer finishes first, the shop returns A’s original receipt.
- If cancellation wins, the writer can never place A. Placing B still needs
  separate approval.

The demo controls which operation runs first using synthetic data in temporary
SQLite databases. It calls no external services. The cancellation guarantee
depends on every writer honoring the shop’s final decision.

Based on [Mikhail’s feedback](https://github.com/Nandish3010/agent-failure-lab/pull/1#issuecomment-8274990359)
and his [queued order test](https://github.com/NexusFox88/hexagon-recovery-examples/blob/46fc409f11c67a26254842ab934109441759a0ed/recovery050/test_late_order.py).

## Recovery tests with other projects

These optional tests run pinned third-party code with synthetic data. Use a
disposable environment without credentials. Standard CI skips these tests.

- [Hexagon refunds](reproductions/hexagon_refund/) kept one refund row but returned a duplicate order error after restart.
- [Inventory ERP](reproductions/inventory_erp/) returned the same receipt on retry and created no order for a rejected request.
- [Telegram Muse Bridge](reproductions/telegram_muse/) sent the same text twice when a simulated photo upload failed once.
- [MemPalace](reproductions/mempalace/) saved two identical diary entries when the first read timed out after a successful write.
- [Cal-ITP](reproductions/cal_itp/) resent all 25 notifications on retry when only the summary email failed.
- [agent-dpd](reproductions/agent_dpd/) saved a second evidence node when the caller retried `add_node` after missing its reply.

## Test your own workflow

Start with the [working ticket fixture](tests/test_recovery.py) and the
[integration guide](reproductions/recovery.md). Wrap one synchronous write,
supply a graph factory and count saved records for one fresh action ID.
Use a disposable destination. Workers execute your code with your permissions.

`result.assert_once()` checks for one record after the crash and one after resume.
A replacement can keep that count at one. The [ticket example](reproductions/support_tickets.py)
also compares the ID, session and description across both observations.

The [external application experiment](reproductions/recovery.md#reproduce-the-external-application-test)
uses a pinned version of Mrityunjay Nagariya's EmbeddableAISupportAgent.

[Optional demos and CLI](agent_failure_lab/examples/README.md) ·
[Payment timeout reproduction](reproductions/README.md) ·
[Contributing and full test suite](CONTRIBUTING.md) ·
[MIT License](LICENSE)
