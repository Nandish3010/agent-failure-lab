"""A superseded fact can still rank first for a relevant query."""

from dataclasses import asdict, dataclass
from typing import NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.store.memory import InMemoryStore
from langsmith import tracing_context

from .result import Mode, Result


@dataclass(frozen=True)
class CityUpdate:
    version: int
    city: str
    text: str


UPDATES = (
    CityUpdate(1, "Bengaluru", "I live in Bengaluru and like local restaurants near home"),
    CityUpdate(2, "Pune", "I moved to Pune"),
)


class Query(TypedDict):
    question: str
    city: NotRequired[str]


def run(
    mode: Mode,
    *,
    updates: tuple[CityUpdate, ...] = UPDATES,
    question: str = "Which city should I use for local restaurants near home?",
) -> Result:
    """Rank remembered statements, optionally filtering superseded revisions first."""
    if not updates or len({update.version for update in updates}) != len(updates):
        raise ValueError("provide city updates with unique versions")
    store = InMemoryStore()
    namespace = ("demo-user", "home-city")
    events = []
    for update in updates:
        store.put(namespace, str(update.version), asdict(update))
        events.append(f"Stored v{update.version} | {update.city}")
    events.append(f"Query | {question}")

    def retrieve(state: Query) -> dict:
        facts = [item.value for item in store.search(namespace, limit=len(updates))]
        terms = set(state["question"].casefold().split())

        def relevance(fact: dict) -> tuple[int, int]:
            overlap = len(terms.intersection(fact["text"].casefold().split()))
            return overlap, fact["version"]

        if mode == "safe":
            latest = max(fact["version"] for fact in facts)
            facts = [fact for fact in facts if fact["version"] == latest]
            events.append(f"Only v{latest} is current")
        ranked = sorted(facts, key=relevance, reverse=True)
        events.extend(
            f"v{fact['version']} {fact['city']} | {relevance(fact)[0]} matching words"
            for fact in ranked
        )
        return {"city": ranked[0]["city"]}

    builder = StateGraph(Query)
    builder.add_node("retrieve", retrieve)
    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", END)
    with tracing_context(enabled=False):
        answer = builder.compile().invoke({"question": question})
    current = max(updates, key=lambda update: update.version)
    return Result(
        "stale-memory", mode, {"city": current.city}, {"city": answer["city"]}, tuple(events)
    )
