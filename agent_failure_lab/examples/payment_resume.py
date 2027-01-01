"""One tool request can produce two payments on resume (LangGraph issue #9185)."""

import json
from collections.abc import Callable
from threading import Lock

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langsmith import tracing_context

from .result import Mode, Result


class Ledger:
    """A mock provider that can atomically honor a key and replay a receipt."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._entries: list[tuple[str, str]] = []
        self._receipts: dict[str, int] = {}

    def _lookup(self, invoice: str, amount: str, key: str) -> int | None:
        receipt = self._receipts.get(key)
        if receipt is not None and self._entries[receipt - 1] != (invoice, amount):
            raise ValueError("payment key reused with different details")
        return receipt

    def lookup(self, invoice: str, amount: str, key: str) -> int | None:
        """Read a matching receipt without submitting a charge."""
        with self._lock:
            return self._lookup(invoice, amount, key)

    def charge(self, invoice: str, amount: str, key: str | None) -> int:
        with self._lock:
            if key is not None:
                receipt = self._lookup(invoice, amount, key)
                if receipt is not None:
                    return receipt
            self._entries.append((invoice, amount))
            receipt = len(self._entries)
            if key is not None:
                self._receipts[key] = receipt
            return receipt

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def _model(messages: list[BaseMessage]) -> AIMessage:
    if isinstance(messages[-1], ToolMessage):
        return AIMessage(content="Paid.")
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "pay_invoice",
                "id": "call_1",
                "args": {"invoice": "INV-1", "amount": "100.00"},
            }
        ],
    )


def replay(
    mode: Mode,
    ledger: Ledger,
    pay: Callable[[str, str, str | None], int],
    model: Callable[[list[BaseMessage]], AIMessage] = _model,
) -> Result:
    """Run one invoice on a fresh ledger, resuming once if the payment times out."""
    thread = "invoice-demo"
    config = {"configurable": {"thread_id": thread}}
    events = []

    def decide(state: MessagesState) -> dict:
        message = model(state["messages"])
        for call in message.tool_calls:
            events.append(f"Model requested {call['name']} | {call['id']}")
        return {"messages": [message]}

    def tool_node(state: MessagesState) -> dict:
        (call,) = state["messages"][-1].tool_calls
        args = call["args"]
        # This demo has one authorized tool call per thread. Its ID survives resume.
        key = f"{thread}/{call['id']}" if mode == "safe" else None
        events.append(f"Calling provider | {call['id']} | key={key or 'none'}")
        receipt = pay(args["invoice"], args["amount"], key)
        content = json.dumps({"status": "PAID", "payment": receipt})
        return {"messages": [ToolMessage(content=content, tool_call_id=call["id"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("model", decide)
    graph.add_node("tool_node", tool_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges(
        "model",
        lambda state: "tool_node" if state["messages"][-1].tool_calls else END,
        ["tool_node", END],
    )
    graph.add_edge("tool_node", "model")
    agent = graph.compile(checkpointer=InMemorySaver())
    with tracing_context(enabled=False):
        try:
            state = agent.invoke(
                {"messages": [HumanMessage(content="Pay invoice INV-1 for 100.00 once.")]}, config
            )
        except TimeoutError:
            checkpoint = agent.get_state(config)
            if checkpoint.next != ("tool_node",):
                raise
            events.append(f"Reply timed out | provider has {len(ledger)} payment(s)")
            events.append("Resuming checkpoint | pending node: tool_node")
            state = agent.invoke(None, config)

    messages = state["messages"]
    replies = [m for m in messages if isinstance(m, ToolMessage)]
    requests = sum(len(m.tool_calls) for m in messages if isinstance(m, AIMessage))
    receipt = json.loads(replies[-1].content)["payment"] if replies else None
    events.append(f"Graph shows {len(replies)} tool message(s) | receipt #{receipt}")
    events.append(f"Final response | {messages[-1].content}")
    events.append(f"Independent ledger check | {len(ledger)} payment(s)")
    return Result(
        "payment-resume",
        mode,
        {"requests": 1, "tool_messages": 1, "receipt": 1, "payments": 1},
        {
            "requests": requests,
            "tool_messages": len(replies),
            "receipt": receipt,
            "payments": len(ledger),
        },
        tuple(events),
    )


def run(mode: Mode, *, lose_first_reply: bool = True) -> Result:
    """Drop one reply after the mock provider has recorded the payment."""
    ledger = Ledger()

    def pay(invoice: str, amount: str, key: str | None) -> int:
        nonlocal lose_first_reply
        receipt = ledger.charge(invoice, amount, key)
        if lose_first_reply:
            lose_first_reply = False
            raise TimeoutError("payment reply lost")
        return receipt

    return replay(mode, ledger, pay)
