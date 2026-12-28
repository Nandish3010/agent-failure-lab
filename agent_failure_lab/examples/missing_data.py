"""A gap before a later threshold crossing can reverse a final decision."""

from typing import NotRequired, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from .result import Mode, Result


class FeedState(TypedDict):
    readings: list[int | None]
    final: NotRequired[str | None]


def _crossing(day: int, value: int) -> str | None:
    if value <= 90:
        return f"lower limit on day {day}"
    if value >= 110:
        return f"upper limit on day {day}"
    return None


def run(mode: Mode, *, readings: tuple[int, ...] = (100, 85, 115), missing_day: int = 2) -> Result:
    """Deliver an incomplete series, then backfill one day on the same thread."""
    if not 1 <= missing_day <= len(readings):
        raise ValueError("missing_day must be a one-based index into readings")
    events = []

    def scan(state: FeedState) -> dict:
        if state.get("final"):
            events.append(f"Already finalized | keeping {state['final']}")
            return {}
        for day, value in enumerate(state["readings"], 1):
            if value is None:
                if mode == "safe":
                    events.append(f"Day {day} missing | defer the decision")
                    break
                events.append(f"Day {day} missing | skip ahead")
                continue
            decision = _crossing(day, value)
            if decision:
                events.append(f"Reading {value} | finalize {decision}")
                return {"final": decision}
        return {"final": None}

    builder = StateGraph(FeedState)
    builder.add_node("scan", scan)
    builder.add_edge(START, "scan")
    builder.add_edge("scan", END)
    graph = builder.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "feed"}}
    incomplete = list(readings)
    incomplete[missing_day - 1] = None
    events.append(f"Initial feed | {incomplete}")
    with tracing_context(enabled=False):
        initial = graph.invoke({"readings": incomplete}, config)
        events.append(f"Backfill day {missing_day} | {readings[missing_day - 1]}")
        final = graph.invoke({"readings": list(readings)}, config)

    # An irreversible decision may only rely on a contiguous prefix of the feed.
    def first_hit(series: tuple[int, ...]) -> str | None:
        for day, value in enumerate(series, 1):
            if hit := _crossing(day, value):
                return hit
        return None

    return Result(
        "missing-data",
        mode,
        expected={"before": first_hit(readings[: missing_day - 1]), "after": first_hit(readings)},
        observed={"before": initial.get("final"), "after": final.get("final")},
        events=tuple(events),
    )
