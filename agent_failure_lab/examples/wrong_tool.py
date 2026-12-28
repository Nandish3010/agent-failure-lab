"""A read-only cancellation question can trigger a write-capable tool."""

from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from .result import Mode, Result

Intent = Literal["read-policy", "confirmed-cancel"]


class Request(TypedDict):
    message: str
    intent: Intent
    proposed: NotRequired[str]
    executed: NotRequired[str]


def run(
    mode: Mode,
    *,
    message: str = "What is the policy if I cancel my order?",
    intent: Intent = "read-policy",
) -> Result:
    """A trusted caller supplies the permitted action separately from the text."""
    allowed = {"read-policy": "get_policy", "confirmed-cancel": "cancel_order"}
    if intent not in allowed:
        raise ValueError(f"unknown intent: {intent}")
    orders = {"demo": "active"}
    events = [f"Request | {message}", f"Confirmed intent | {intent}"]

    def get_policy() -> str:
        return "Orders can be cancelled before dispatch"

    def cancel_order() -> str:
        orders["demo"] = "cancelled"
        return "Order cancelled"

    tools = {"get_policy": get_policy, "cancel_order": cancel_order}

    def propose(state: Request) -> dict:
        # This deliberately weak selector models a plausible wrong tool call.
        tool = "cancel_order" if "cancel" in state["message"].casefold() else "get_policy"
        events.append(f"Keyword selector proposed {tool}")
        return {"proposed": tool}

    def dispatch(state: Request) -> dict:
        tool = state["proposed"]
        if mode == "safe" and tool != allowed[state["intent"]]:
            events.append(f"Blocked {tool} | incompatible with intent")
            tool = allowed[state["intent"]]
        reply = tools[tool]()
        events.append(f"Executed {tool} | {reply}")
        return {"executed": tool}

    builder = StateGraph(Request)
    builder.add_node("propose", propose)
    builder.add_node("dispatch", dispatch)
    builder.add_edge(START, "propose")
    builder.add_edge("propose", "dispatch")
    builder.add_edge("dispatch", END)
    with tracing_context(enabled=False):
        result = builder.compile().invoke({"message": message, "intent": intent})
    return Result(
        "wrong-tool",
        mode,
        expected={
            "tool": allowed[intent],
            "order": "active" if intent == "read-policy" else "cancelled",
        },
        observed={"tool": result["executed"], "order": orders["demo"]},
        events=tuple(events),
    )
