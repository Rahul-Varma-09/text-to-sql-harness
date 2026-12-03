"""T3: P3.3 retrieval recall on real Qdrant (hybrid search, the configured embeddings), with
the starter model's cards competing against every unmodelled bronze/silver table. Every
member a business question needs must be in what retrieval hands IR generation, within the
configured budget. Run with `make test-int ENGINE=qdrant`."""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

from adapter_vector_qdrant import QdrantVectorStore
from app.vectors import build_vectors
from harness.config import load_settings
from harness.core import ObjectKind, SemanticModel
from harness.knowledge import ObjectSummary
from harness.query import Retriever
from harness.semantic import CardIndex, YamlSemanticStore, build_cards
from testkit.seed import TABLES

pytestmark = pytest.mark.qdrant

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO_ROOT / ".env.integration")

CASES: list[tuple[str, set[str]]] = [
    ("what was GMV last month", {"orders.gross_order_value", "orders.order_date"}),
    ("total sales by city", {"orders.revenue"}),
    ("AOV trend this quarter", {"orders.avg_order_value"}),
    ("how many orders got cancelled", {"orders.cancelled_orders"}),
    ("discount given on orders", {"orders.discounts"}),
    ("orders split by payment method", {"orders.payment_method"}),
    ("fleet size by transporter", {"vehicles.vehicle_count", "vehicles.transporter"}),
    ("number of deliveries per channel", {"shipments.shipment_count", "shipments.channel"}),
    ("how much did we bill customers", {"shipments.billed_value"}),
    ("delivery charges collected", {"shipments.delivery_charges"}),
    ("delivery status breakdown", {"shipments.app_status"}),
    ("crates carried per trip", {"trips.crates"}),
    ("how many dark stores do we have", {"fulfilment_centres.fc_count"}),
    ("customers by segment", {"customers.segment"}),
    ("lifetime revenue per customer", {"customers.lifetime_revenue"}),
    ("consignments sent last week", {"shipments.shipment_count"}),
    ("delivery runs from each hub", {"trips.trip_count"}),
    ("revenue by vehicle type", {"orders.revenue", "vehicles.vehicle_type"}),
]


def _tables() -> list[ObjectSummary]:
    return [
        ObjectSummary(
            object_id=f"o-{t.qualified}",
            namespace=t.database,
            name=t.name,
            kind=ObjectKind.TABLE,
            columns=len(t.columns),
            grouped_columns=0,
            described_columns=0,
            estimated_rows=None,
            description=None,
            removed=False,
            last_seen_run="r1",
        )
        for t in TABLES
    ]


@pytest.fixture
async def lab() -> AsyncIterator[tuple[SemanticModel, Retriever]]:
    vectors = build_vectors(SETTINGS)
    assert isinstance(vectors, QdrantVectorStore)
    collection = f"retrieval_{uuid4().hex[:10]}"
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    cards = CardIndex(vectors, collection)
    await cards.rebuild(build_cards(model, {"dw_ch": _tables()}))
    yield model, Retriever(cards, None, SETTINGS.retrieval)
    await vectors._client.delete_collection(
        f"{SETTINGS.stores.vector_collection_prefix}{collection}"
    )
    await vectors.close()


async def test_retrieval_recall(lab: tuple[SemanticModel, Retriever]) -> None:
    model, retriever = lab
    misses = []
    for question, expected in CASES:
        found = await retriever.retrieve(question, model)
        assert found.total_tokens <= SETTINGS.retrieval.token_budget
        if missing := expected - set(found.members):
            misses.append(f"{question!r}: missing {sorted(missing)}; entities {found.entities}")
    print(f"retrieval recall {1 - len(misses) / len(CASES):.2f}", *misses, sep="\n")
    assert not misses, "\n".join(misses)
