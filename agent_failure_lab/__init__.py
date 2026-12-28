"""Deterministic LangGraph failure experiments with isolated local tools."""

from . import missing_data, payment_resume, retry_loop, stale_memory, wrong_tool
from .orders import (
    ExperimentResult,
    LostResponse,
    OrderRun,
    StoredOrder,
    ToolAttempt,
    run_experiment,
)
from .result import Mode, Result

__all__ = [
    "SCENARIOS",
    "ExperimentResult",
    "LostResponse",
    "Mode",
    "OrderRun",
    "Result",
    "StoredOrder",
    "ToolAttempt",
    "run_experiment",
    "run_scenario",
]


DEFAULT_ORDER_ID = "demo-order-001"


def _order_timeout(mode: Mode, order_id: str = DEFAULT_ORDER_ID) -> Result:
    experiment = run_experiment("idempotent" if mode == "safe" else "unsafe", order_id)
    (run,) = experiment.runs
    events = []
    for number, attempt in enumerate(run.attempts, start=1):
        action = "committed" if attempt.inserted else "reused"
        outcome = "response timed out" if attempt.response_lost else "response received"
        events.append(f"Attempt {number} | {action} order #{attempt.order_id} | {outcome}")
        if number == run.attempts_before_resume:
            events.append(
                f"Retry budget exhausted | resuming checkpoint at {', '.join(run.pending_nodes)}"
            )
    events.extend(
        [
            f"Graph received order #{run.acknowledged_order_id}",
            f"Tool attempts: {len(run.attempts)}",
        ]
    )
    return Result(
        "order-timeout",
        mode,
        {"orders": 1},
        {"orders": len(experiment.stored_orders)},
        tuple(events),
    )


_SCENARIOS = {
    "order-timeout": _order_timeout,
    "payment-resume": payment_resume.run,
    "missing-data": missing_data.run,
    "stale-memory": stale_memory.run,
    "wrong-tool": wrong_tool.run,
    "retry-loop": retry_loop.run,
}
SCENARIOS = tuple(_SCENARIOS)


def run_scenario(name: str, mode: Mode, **inputs) -> Result:
    """Run one experiment with optional scenario-specific inputs."""
    if name not in _SCENARIOS:
        raise ValueError(f"unknown scenario: {name}")
    if mode not in ("unsafe", "safe"):
        raise ValueError(f"unknown mode: {mode}")
    return _SCENARIOS[name](mode, **inputs)
