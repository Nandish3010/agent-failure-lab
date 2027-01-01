# When a reply sends the text twice

In [Telegram Muse Bridge #1](https://github.com/morinohikari/telegram-muse-bridge/issues/1),
@sajjadele reported repeated text and a missing photo. Their worker supplied
`outbox/slide1.png`, but the attachment root was already `outbox`. The bridge
looked for `outbox/outbox/slide1.png` after sending the text.

## Try it

Use Git and [uv](https://docs.astral.sh/uv/) on Linux or macOS. Start in
a fresh directory without credentials.

```sh
git clone --depth 1 --branch pilot/telegram-muse https://github.com/Nandish3010/agent-failure-lab.git
cd agent-failure-lab
uv run --locked python -m reproductions.telegram_muse.check
```

The [check](check.py) downloads and runs two pinned revisions in a temporary
directory. The bridge uses a local fake Telegram client, a synthetic Persian
reply with RTL formatting and a placeholder file. It needs no bot token and
sends nothing to Telegram. To use an existing Git clone containing both
commits, append `--bridge /path/to/telegram-muse-bridge` to the last command.

| Version and input | Texts accepted | Photos accepted | Queue outcome |
| --- | ---: | ---: | --- |
| [Reported revision](https://github.com/morinohikari/telegram-muse-bridge/blob/0c0f63d49dc686fc786964c96e93f0e8918f2af0/bridge/daemon.py#L305-L389), `outbox/slide1.png` | 8 | 0 | Parked after eight attempts |
| [799406b](https://github.com/morinohikari/telegram-muse-bridge/blob/799406b523a2b07bbbeacd8ce550388d4f67c8e8/bridge/daemon.py#L523-L677), same path | 1 | 0 | Parked immediately |
| 799406b, `slide1.png` | 1 | 1 | Delivered |
| 799406b, `slide1.png`, first upload fails | 2 | 1 | Delivered on retry |
| 799406b, `slide1.png`, worker stops after text | 2 | 1 | Delivered on restart |

Exit 0 means the test observed all these outcomes, **including the duplicates**.
Try appending `--failures 2`. Do two temporary upload failures produce
three identical texts and one photo? That flag changes only the fourth row.

## What the tests distinguish

The first four rows run the bridge's own reply loop synchronously. The test
advances polling to each saved retry time. The bridge decides when to retry,
park or delete the file. [54b1f00](https://github.com/morinohikari/telegram-muse-bridge/commit/54b1f0045e1c4cac6b1971a6f6ea3baaeaedfdfa)
added immediate parking for validation errors. A temporary upload failure
still retries the whole reply, including the already accepted text.

The last row uses [Agent Failure Lab](../../agent_failure_lab/recovery.py)
and a one-node LangGraph test wrapper around `Daemon.deliver_file`. The first
worker dies when `send_text` returns. The parent checks the local delivery
log and finds one text and a pending reply. A fresh process resumes the same
thread and reads the same queue file. The log then contains the identical
text twice and the photo once. The queue has cleared.

The restart is a separate fault injected by the test. The bridge itself
doesn't need LangGraph. This checks outbound queue behavior. It doesn't
measure Telegram's network behavior or inbound update deduplication.
