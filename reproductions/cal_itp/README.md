# When a summary retry repeats all 25 notifications

In [Cal-ITP data-infra #5902](https://github.com/cal-itp/data-infra/issues/5902),
@fsalemi reported that a batch of 25 issues failed on the 17th email twice.
The first 16 notifications repeated, and neither attempt sent the weekly summary.

## Run the check

Start in a fresh directory with Git and [uv](https://docs.astral.sh/uv/).

```sh
git clone --depth 1 --branch pilot/cal-itp https://github.com/Nandish3010/agent-failure-lab.git
cd agent-failure-lab
uv run --locked python -m reproductions.cal_itp.check
```

The [check](check.py) downloads one [pinned Python file](https://github.com/cal-itp/data-infra/blob/1a088c4e1ae92054d66100333b8965727f82a64c/airflow/plugins/operators/airtable_issues_email_operator.py#L121-L139),
verifies its SHA-256 and runs the unmodified email operator with synthetic
rows. A temporary local inbox replaces Airflow's email function. No credentials,
mail server or live tickets are involved. To skip the download, append
`--source /path/to/data-infra` with the same operator file.

| Case | Notifications accepted | Distinct notifications | Summaries |
| --- | ---: | ---: | ---: |
| No failure | 25 | 25 | 1 |
| Notification 17 fails twice | 32 | 16 | 0 |
| Same batch then replayed successfully | 57 | 25 | 1 |
| Only the summary fails, then one retry | 50 | 25 | 1 |
| Worker stops after notification 16, then resumes | 41 | 25 | 1 |

Exit 0 means the inbox matched these outcomes, including duplicates.
Try `--fail-at 25`. Two interrupted attempts should leave 48 notifications
for 24 distinct issues. Replaying the batch should bring the total to 73.

## What this isolates

The [DAG allows one retry](https://github.com/cal-itp/data-infra/blob/1a088c4e1ae92054d66100333b8965727f82a64c/airflow/dags/airtable_issue_management.py#L123-L133).
The test calls `execute` again with the same inputs, without running the scheduler.
Each attempt starts at the first row and [sends the summary last](https://github.com/cal-itp/data-infra/blob/1a088c4e1ae92054d66100333b8965727f82a64c/airflow/plugins/operators/airtable_issues_email_operator.py#L236-L250).
The injected timeout occurs **before** the inbox accepts the selected message.
The report does not establish whether the server accepted that message or
whether the later manual run used identical inputs. The 57 count is local.

The final row uses [Agent Failure Lab](../../agent_failure_lab/recovery.py)
to stop a worker just after the inbox accepts notification 16. A fresh worker
resumes the same LangGraph test wrapper. The parent checks the full sequence
of recipients, subjects and bodies, and sees notification 16 twice.

A regression target for either ticket system is to retry a failed summary
without resending any successful notification. If a reply was lost after
a possible acceptance, check the destination before deciding to resend.
