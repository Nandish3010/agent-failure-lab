# Contributing to Agent Failure Lab

Start with a write that can run twice. What did the workflow intend to save,
where can we observe the result and what should a second approval allow?
A short description of a real failure is useful even without code.

## Reproduce a recovery failure

1. Run the [recovery quickstart](README.md#run-a-recovery-test) from a clone of the repo.
2. Adapt the [local ticket fixture](tests/test_recovery.py) to another disposable writer.
   Use synthetic inputs and a fresh action ID. Read the destination independently.
3. Show that an unsafe retry fails for the right reason. Check the protected path
   and a second, legitimate approval with the same text. If identity matters, compare
   the saved records as in the [replacement tests](tests/test_recovery_identity.py).
4. Describe any limits. The [integration guide](reproductions/recovery.md) explains
   what counts as an inconclusive run and how to isolate the worker.

Use test services only. Remove credentials, private prompts, customer data and
internal URLs from code, logs and screenshots.

## Report an issue or improve an example

Search open and closed issues and pull requests for similar reports. Include
the command, OS, Python and uv versions, expected result and smallest example
that shows the problem. For a reported upstream issue, credit the author and
explain how your reproduction differs from the original environment.

Keep the [optional demos](agent_failure_lab/examples/README.md) separate from
the recovery library. To add one, follow [wrong_tool.py](agent_failure_lab/examples/wrong_tool.py),
register its `run` function in [the registry](agent_failure_lab/examples/__init__.py)
and update the examples table. Use the same inputs and expected outcome for both
modes, disable tracing and bound every loop. Test both modes and a legitimate action.

## Open a pull request

Small fixes can go straight to a pull request. For larger changes, start an issue
to compare approaches. Branch from `main` and run the [CI checks](.github/workflows/test.yml)
from the project root with [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
uv sync --locked
uv run --frozen --offline python -m unittest discover -s tests -v
uv run --frozen --offline python -m agent_failure_lab --scenario all --mode safe --check
```

Open the pull request against `main`. Link the issue if there is one and give
reviewers a command they can run, the expected result and any checks you skipped.
