"""Follow-up cases (P3.9): a previous query over the starter model and follow-ups to it, with
retrieval for the follow-up from the in-memory card index. Shared by the delta generator's
unit tests and its replay test."""

from datetime import date
from pathlib import Path
from typing import Any

from harness.config import RetrievalSettings
from harness.core import InMemoryVectorStore, QueryIR, SemanticModel
from harness.query import Retrieval, Retriever
from harness.semantic import CardIndex, YamlSemanticStore, build_cards

REPO = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 2)
BASE_QUESTION = "shipments by channel last month in Mumbai"
BASE = QueryIR.model_validate(
    {
        "metrics": ["shipments.shipment_count"],
        "dimensions": ["shipments.channel"],
        "filters": [{"member": "shipments.customer_city", "op": "equals", "values": ["Mumbai"]}],
        "time": {
            "dimension": "orders.order_date",
            "period": {"kind": "relative", "unit": "month", "count": 1},
        },
    }
)

# follow-up, and what any good answer gives: the dimensions and the customer-city filter values
CASES: list[tuple[str, dict[str, Any]]] = [
    ("now by vehicle type", {"dimensions": ("vehicles.vehicle_type",), "city": ("Mumbai",)}),
    (
        "same for Pune, but only last week",
        {"dimensions": ("shipments.channel",), "city": ("Pune",), "period_unit": "week"},
    ),
]


async def follow_up_retrieval(
    question: str, settings: RetrievalSettings
) -> tuple[SemanticModel, Retrieval]:
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    cards = CardIndex(InMemoryVectorStore())
    await cards.rebuild(build_cards(model))
    # as the ask pipeline does for a follow-up: the previous query's members come along
    return model, await Retriever(cards, None, settings).retrieve(question, model, previous=BASE)
