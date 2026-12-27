"""Run a timeout-after-commit experiment against a local mock order service."""

import argparse
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy
from langsmith import tracing_context

Mode = Literal["unsafe", "idempotent"]
MAX_ATTEMPTS = 2
LOST_RESPONSES = 2


class LostResponse(TimeoutError):
    """The service handled the request, but the caller timed out."""


class OrderState(TypedDict):
    logical_id: str
    order_id: NotRequired[int]


@dataclass(frozen=True)
class StoredOrder:
    order_id: int
    logical_id: str


@dataclass(frozen=True)
class ToolAttempt:
    order_id: int
    inserted: bool
    response_lost: bool


@dataclass(frozen=True)
class OrderRun:
    logical_id: str
    attempts: tuple[ToolAttempt, ...]
    attempts_before_resume: int
    pending_nodes: tuple[str, ...]
    acknowledged_order_id: int


@dataclass(frozen=True)
class ExperimentResult:
    runs: tuple[OrderRun, ...]
    stored_orders: tuple[StoredOrder, ...]


def _accept_order(
    store: sqlite3.Connection, logical_id: str, mode: Mode
) -> tuple[int, bool]:
    key = logical_id if mode == "idempotent" else None
    with store:
        inserted = store.execute(
            """
            INSERT INTO orders (logical_id, idempotency_key) VALUES (?, ?)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING order_id
            """,
            (logical_id, key),
        ).fetchone()
        if inserted is not None:
            return inserted[0], True

        existing = store.execute(
            "SELECT order_id FROM orders WHERE idempotency_key = ?", (key,)
        ).fetchone()
        return existing[0], False


def _run_order(store: sqlite3.Connection, mode: Mode, logical_id: str) -> OrderRun:
    attempts: list[ToolAttempt] = []

    def submit_order(state: OrderState) -> dict[str, int]:
        order_id, inserted = _accept_order(store, state["logical_id"], mode)
        # The database transaction has committed before the response is dropped.
        response_lost = len(attempts) < LOST_RESPONSES
        attempts.append(ToolAttempt(order_id, inserted, response_lost))
        if response_lost:
            raise LostResponse("the order service response timed out")
        return {"order_id": order_id}

    builder = StateGraph(OrderState)
    builder.add_node(
        "submit_order",
        submit_order,
        retry_policy=RetryPolicy(
            max_attempts=MAX_ATTEMPTS,
            initial_interval=0,
            jitter=False,
            retry_on=LostResponse,
        ),
    )
    builder.add_edge(START, "submit_order")
    builder.add_edge("submit_order", END)
    graph = builder.compile(checkpointer=InMemorySaver())

    config = {"configurable": {"thread_id": "order-test"}}
    attempts_before_resume = 0
    pending_nodes = ()
    try:
        state = graph.invoke({"logical_id": logical_id}, config)
    except LostResponse:
        attempts_before_resume = len(attempts)
        pending_nodes = graph.get_state(config).next
        state = graph.invoke(None, config)

    return OrderRun(
        logical_id=logical_id,
        attempts=tuple(attempts),
        attempts_before_resume=attempts_before_resume,
        pending_nodes=pending_nodes,
        acknowledged_order_id=state["order_id"],
    )


def run_experiment(mode: Mode, *logical_ids: str) -> ExperimentResult:
    """Run each logical order against a fresh, shared mock service and read its rows."""
    if mode not in ("unsafe", "idempotent"):
        raise ValueError(f"unknown mode: {mode}")
    if not logical_ids or any(not logical_id for logical_id in logical_ids):
        raise ValueError("provide at least one nonempty logical order ID")

    # A LangGraph worker thread calls the mock service. The graph has one node and
    # invokes it serially, so the worker and the caller never use SQLite concurrently.
    with (
        closing(sqlite3.connect(":memory:", check_same_thread=False)) as store,
        tracing_context(enabled=False),
    ):
        store.execute(
            """
            CREATE TABLE orders (
                order_id INTEGER PRIMARY KEY,
                logical_id TEXT NOT NULL,
                idempotency_key TEXT UNIQUE
            )
            """
        )
        runs = tuple(_run_order(store, mode, logical_id) for logical_id in logical_ids)
        rows = store.execute("SELECT order_id, logical_id FROM orders ORDER BY order_id")
        stored_orders = tuple(StoredOrder(*row) for row in rows)
    return ExperimentResult(runs, stored_orders)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("unsafe", "idempotent"), required=True)
    parser.add_argument("--order-id", default="demo-order-001", help="logical order ID")
    args = parser.parse_args()
    if not args.order_id:
        parser.error("--order-id must be nonempty")

    result = run_experiment(args.mode, args.order_id)
    run = result.runs[0]
    print(f"{args.mode} mode | logical order {run.logical_id}")
    for number, attempt in enumerate(run.attempts, start=1):
        action = "committed" if attempt.inserted else "reused"
        outcome = "response timed out" if attempt.response_lost else "response received"
        print(f"  Attempt {number} | {action} order #{attempt.order_id} | {outcome}")
        if number == run.attempts_before_resume:
            nodes = ", ".join(run.pending_nodes)
            print(f"  Retry budget exhausted | resuming checkpoint at {nodes}")
    print(f"  Graph received order #{run.acknowledged_order_id}")
    print(f"Tool attempts: {len(run.attempts)}")
    print(f"Stored orders: {len(result.stored_orders)}")


if __name__ == "__main__":
    main()
