# Can the second Stop hook duplicate a diary entry?

[MemPalace #876](https://github.com/techempower-org/mempalace/issues/876)
asks what happens when a short checkpoint commits but the first read cannot
confirm it. The [upstream diary tests](https://github.com/techempower-org/mempalace/blob/0bd02afc2e35522f7731219ba697dfa9a56b15b2/tests/mcp/test_diary.py#L385-L439)
check the uncertain reply. The [save-point test](https://github.com/techempower-org/mempalace/blob/0bd02afc2e35522f7731219ba697dfa9a56b15b2/tests/test_hooks_cli.py#L585-L611)
mocks the writer. This [reproduction](check.py) runs the two together.

## Run with Git and uv

Use a disposable environment without credentials. From a new directory run

```sh
git clone --depth 1 --branch pilot/mempalace https://github.com/Nandish3010/agent-failure-lab.git
cd agent-failure-lab
uv run --locked --with chromadb==1.5.7,python-dateutil==2.9.0.post0 python -m reproductions.mempalace.check
```

The default command fetches [MemPalace 0bd02afc](https://github.com/techempower-org/mempalace/tree/0bd02afc2e35522f7731219ba697dfa9a56b15b2)
and exits successfully when it reproduces the following behavior. Each case
starts with a new local Chroma collection and 15 synthetic messages.

| First stop | Rows before → after first stop → after unchanged second stop | Save marker after each stop |
| --- | --- | --- |
| Confirmed | 0 → 1 → 1 | 15 → 15 |
| First read raises a timeout | 0 → 1 → 2 | absent → 15 |
| First read returns no IDs with `reads_may_lag_writes` | 0 → 1 → 2 | absent → 15 |

In both failing cases the diary tool returns `DiaryReadBackFailed` and the
original entry ID. The hook leaves the marker unset. The second stop stores
identical text under a new ID. The test reopens the collection between stops
and checks the original row survives. A full interval of new messages after
a confirmed save produces a distinct second checkpoint.

## Use it as a failing regression test

Append `--require-once` to the last command. On this revision it fails with
`#876 expected one row per case, got [2, 2]`. To try a candidate fix, add
`--source /path/to/mempalace` as well. That runs the code in your trusted
local checkout. The assertion checks the saved ID, content and marker. The
format of any future pending-ID state is up to the implementation.

## Two additional checks

- With one new message after a timeout, the next stop writes a **different**
  checkpoint and advances the marker to 16. A reconciliation policy needs to
  distinguish new messages from an unchanged transcript.
- [Agent Failure Lab](../../agent_failure_lab/recovery.py) stops a worker
  after a successful diary reply and before the hook records its marker.
  A new worker resumes the same test graph and produces a second identical
  row. This separate experiment has no read fault. LangGraph supplies the
  test driver. The reported two-stop failure requires no worker crash.

The test runs MemPalace's direct Stop hook and diary tool under a temporary
home. It substitutes a local Chroma collection with fixed vectors, injects
the first-read behavior and disables background transcript mining. No model,
daemon, accounts or personal transcripts are needed. The delayed read is a
simulation. The test does not run Milvus or test concurrent writers.
