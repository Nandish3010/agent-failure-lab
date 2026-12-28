"""Exercise a looping tool call with a controlled, finite execution ceiling."""

from typing import Literal, NotRequired, TypedDict

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from .result import Mode, Result

Reply = Literal["unavailable", "invalid", "ok"]
ATTEMPT_BUDGET = 3
# The graph limit protects the lab if the agent ignores its own retry budget.
GRAPH_LIMIT = 8


class Lookup(TypedDict):
    attempts: int
    reply: NotRequired[Reply]


def run(mode: Mode, *, replies: tuple[Reply, ...] = ("unavailable",)) -> Result:
    """Replay the final reply indefinitely once the scripted service runs out."""
    if not replies or any(reply not in ("unavailable", "invalid", "ok") for reply in replies):
        raise ValueError("provide one or more service replies: unavailable, invalid or ok")
    calls = []
    events = []

    def response(index: int) -> Reply:
        return replies[min(index, len(replies) - 1)]

    def lookup(state: Lookup) -> dict:
        reply = response(state["attempts"])
        calls.append(reply)
        events.append(f"Lookup {len(calls)} | {reply}")
        return {"reply": reply, "attempts": state["attempts"] + 1}

    def route(state: Lookup) -> str:
        if state["reply"] == "ok":
            return END
        if mode == "safe" and (state["reply"] == "invalid" or state["attempts"] >= ATTEMPT_BUDGET):
            return END
        return "lookup"

    builder = StateGraph(Lookup)
    builder.add_node("lookup", lookup)
    builder.add_edge(START, "lookup")
    builder.add_conditional_edges("lookup", route, ["lookup", END])
    graph = builder.compile()
    with tracing_context(enabled=False):
        try:
            result = graph.invoke({"attempts": 0}, {"recursion_limit": GRAPH_LIMIT})
        except GraphRecursionError:
            outcome = "graph limit"
        else:
            outcome = {"ok": "success", "invalid": "rejected", "unavailable": "budget exhausted"}[
                result["reply"]
            ]
    events.append(f"Stopped | {outcome}")

    # The service contract permits retries only until the first definitive reply.
    expected = {"calls": ATTEMPT_BUDGET, "stop": "budget exhausted"}
    for index in range(ATTEMPT_BUDGET):
        reply = response(index)
        if reply != "unavailable":
            expected = {"calls": index + 1, "stop": "success" if reply == "ok" else "rejected"}
            break
    return Result(
        "retry-loop", mode, expected, {"calls": len(calls), "stop": outcome}, tuple(events)
    )
