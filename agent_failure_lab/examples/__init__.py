"""Deterministic LangGraph examples with isolated local tools."""

from . import missing_data, orders, payment_resume, retry_loop, stale_memory, wrong_tool
from .result import Mode, Result

_SCENARIOS = {
    "order-timeout": orders.run,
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
