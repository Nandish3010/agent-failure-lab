# One invoice, two payments

This local experiment follows [Furkhan Shaikh's LangGraph report #9185](https://github.com/langchain-ai/langgraph/issues/9185).
It compares what the graph remembers with what the payment provider actually recorded.
Both runs end with “Paid.” Only one passes the ledger check.

## Run the HTTP reproduction

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run the following command
from the project root, the directory containing both `agent_failure_lab/` and `reproductions/`.

```sh
uv run --no-project --python 3.13.9 --with-requirements reproductions/requirements-9185.txt python -m reproductions.langgraph_9185
```

The first run may download Python and dependencies. The two test servers run on
`127.0.0.1` using temporary ports. The chat endpoint returns scripted messages. The
provider records mock payments in memory. No model subscription, credentials or real
payment service are needed.

| Provider behavior | HTTP attempts | Saved tool messages | Receipt returned | Ledger entries |
| --- | ---: | ---: | ---: | ---: |
| Treat every call as new | 2 | 1 | #2 | 2 |
| Honor the same key twice | 2 | 1 | #1 | 1 |

The command asserts both outcomes. The duplicate in the first run is intentional.

## What happens

1. The model requests one payment of 100.00 for the fictional invoice `INV-1`.
2. The provider records it immediately, then waits five seconds before replying. The tool times out after two seconds.
3. The failed tool node has no saved result. Calling `invoke(None, config)` once on the same thread replays the tool call with its original ID. The first payment remains in the provider's ledger.
4. In the safe run, the tool passes the same `Idempotency-Key` both times. The provider checks that key and the payment details under one lock. It returns the original receipt on replay. Conflicting details for an existing key raise an error.

The [maintainer explained the replay behavior](https://github.com/langchain-ai/langgraph/issues/9185#issuecomment-6221463411).
The safeguard lives in the tool and mock provider. It leaves LangGraph unchanged.

## Scope and limits

The HTTP run pins the five package versions from the report, including LangGraph 1.2.12,
and runs on Python 3.13.9. This is an independent reconstruction tested on macOS.
The report used Windows 11. The fast lab scenario uses LangGraph 1.3.6 and raises
a timeout immediately after the write, so ordinary tests need no sockets or delays.

One authorized action per fresh thread makes the thread and tool call ID sufficient
for this replay. A new model decision could issue a new call ID for the same intent.
This example does not cover that case, durable storage across process restarts, or a
provider that ignores the key. When the outcome cannot be verified, preserve the
uncertainty and reconcile it before attempting another charge.
