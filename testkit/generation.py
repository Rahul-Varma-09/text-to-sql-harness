"""IR generation cases for the P3.4 replay test: questions over the starter model, retrieved
from the in-memory card index (no value index, so prompts don't depend on seed data), and
what any good answer satisfies. ``make record`` refreshes their recordings."""

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from harness.config import RetrievalSettings
from harness.core import InMemoryVectorStore, SemanticModel
from harness.query import GenerationStatus, Retrieval, Retriever
from harness.semantic import CardIndex, YamlSemanticStore, build_cards

TODAY = date(2026, 12, 2)
REPO = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class GenerationCase:
    question: str
    status: GenerationStatus
    metrics: frozenset[str] = field(default_factory=frozenset)
    dimensions: frozenset[str] = field(default_factory=frozenset)
    time_entity: str | None = None
    """The time window is on a time dimension of this entity; None: no time window."""
    limit: int | None = None


CASES = [
    GenerationCase(
        "what was GMV last month by city",
        GenerationStatus.OK,
        frozenset({"orders.gross_order_value"}),
        frozenset({"customers.city"}),
        time_entity="orders",
    ),
    GenerationCase(
        "top 5 transporters by fleet size",
        GenerationStatus.OK,
        frozenset({"vehicles.vehicle_count"}),
        frozenset({"vehicles.transporter"}),
        limit=5,
    ),
    GenerationCase(
        "how many orders got cancelled last week",
        GenerationStatus.OK,
        frozenset({"orders.cancelled_orders"}),
        time_entity="orders",
    ),
    GenerationCase("average employee attendance by team", GenerationStatus.CANNOT_ANSWER),
]


async def retrieval_for(
    question: str, settings: RetrievalSettings
) -> tuple[SemanticModel, Retrieval]:
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    cards = CardIndex(InMemoryVectorStore())
    await cards.rebuild(build_cards(model))
    return model, await Retriever(cards, None, settings).retrieve(question, model)
