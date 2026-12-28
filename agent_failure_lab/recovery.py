"""Check a synchronous LangGraph workflow against a disposable, observable destination."""

import math
import multiprocessing
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from inspect import isawaitable, iscoroutinefunction
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langsmith import tracing_context

_CRASH = 77


class RecoveryNotVerified(RuntimeError):
    """The requested crash, checkpoint, recovery or observation could not be verified."""


@dataclass(frozen=True)
class RecoveryResult:
    thread_id: str
    attempts: int
    after_crash: int
    after_resume: int

    @property
    def passed(self) -> bool:
        return self.after_crash == self.after_resume == 1

    def assert_once(self) -> None:
        """Fail a unittest or pytest test when the destination contains the wrong count."""
        if not self.passed:
            raise AssertionError(
                f"{self.thread_id}: expected one saved record, saw {self.after_crash} "
                f"after crash and {self.after_resume} after resume ({self.attempts} calls)"
            )


def _worker(build, inputs, thread_id, folder, resume):
    # The parent alone keeps the observer. Never exit the caller's test process.
    def watch(write):
        if iscoroutinefunction(write):
            raise TypeError("watch requires a synchronous write")

        @wraps(write)
        def wrapped(*args, **kwargs):
            with (folder / "attempts").open("ab") as attempts:
                attempts.write(b"1")
            result = write(*args, **kwargs)
            if isawaitable(result):
                raise TypeError("watch requires a synchronous write")
            if not resume:
                (folder / "crashed").touch()
                os._exit(_CRASH)
            return result

        return wrapped

    config = {"configurable": {"thread_id": thread_id}}
    with (
        tracing_context(enabled=False),
        SqliteSaver.from_conn_string(str(folder / "checkpoint.db")) as saver,
    ):
        graph = build(saver, watch)
        if resume and not graph.get_state(config).next:
            raise RecoveryNotVerified("No pending node on the saved thread")
        graph.invoke(None if resume else inputs, config, durability="sync")
        if resume:
            state = graph.get_state(config)
            if state.next or state.tasks:
                raise RecoveryNotVerified("The graph is still pending after resume")
            (folder / "finished").touch()


def _run(build, inputs, thread_id, folder, resume, timeout):
    phase = "resume" if resume else "crash"
    process = multiprocessing.get_context("spawn").Process(
        target=_worker, args=(build, inputs, thread_id, folder, resume)
    )
    process.start()
    try:
        process.join(timeout)
        if process.is_alive():
            raise RecoveryNotVerified(f"{phase} worker timed out after {timeout}s")
        marker = folder / ("finished" if resume else "crashed")
        expected = 0 if resume else _CRASH
        if process.exitcode != expected or not marker.is_file():
            raise RecoveryNotVerified(
                f"{phase} not verified (worker exit {process.exitcode}). "
                "Check the graph factory, watched write and saved thread."
            )
    finally:
        if process.is_alive():
            process.kill()
            process.join()
        process.close()


def _read_count(count, phase):
    try:
        value = count()
    except Exception as exc:
        raise RecoveryNotVerified(f"Cannot read the destination {phase}") from exc
    if type(value) is not int or value < 0:
        raise RecoveryNotVerified(f"Expected a nonnegative integer count {phase}")
    return value


def check_recovery(
    build: Callable[[SqliteSaver, Callable], Any],
    inputs: dict,
    *,
    thread_id: str,
    count: Callable[[], int],
    timeout: float = 30,
) -> RecoveryResult:
    """Crash after the first watched return, then resume once in a fresh process.

    build(checkpointer, watch) runs in each spawned worker. It must return a compiled
    graph using the supplied checkpointer and wrap the write with watch(write).
    count() runs in the parent and must query only this new action in a disposable
    test destination. Use synchronous, immediately visible writes. This runs real
    application code with the caller's permissions. It is not a network sandbox.
    """
    if (
        not thread_id
        or not thread_id.strip()
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("Provide a thread ID and a finite positive worker timeout")
    if _read_count(count, "before the run") != 0:
        raise RecoveryNotVerified("Use a fresh action ID with no existing records")
    with tempfile.TemporaryDirectory(prefix="afl-recovery-") as tmp:
        folder = Path(tmp)
        _run(build, inputs, thread_id, folder, False, timeout)
        first = _read_count(count, "after crash")
        if first == 0:
            raise RecoveryNotVerified(
                "The watched call returned without an observable write"
            )
        _run(build, None, thread_id, folder, True, timeout)
        final = _read_count(count, "after resume")
        return RecoveryResult(
            thread_id, (folder / "attempts").stat().st_size, first, final
        )
