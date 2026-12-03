"""T3, Phase 2 exit gate: card search recall. Cards for the starter semantic model plus every
unmodelled bronze/silver table (123 table cards competing at level 2) are indexed in real
Qdrant with the configured embeddings; business questions, in the business's own words, must
find the right card in the top 5 of their level.

The questions mix paraphrase ("dark stores"), vocabulary ("GMV") and plain names, so both
halves of hybrid search have to do their part. Run with `make test-int ENGINE=qdrant`.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

from adapter_vector_qdrant import QdrantVectorStore
from app.vectors import build_vectors
from harness.config import load_settings
from harness.core import ObjectKind
from harness.knowledge import ObjectSummary
from harness.semantic import CardIndex, CardLevel, YamlSemanticStore, build_cards
from testkit.seed import TABLES

pytestmark = pytest.mark.qdrant

REPO_ROOT = Path(__file__).resolve().parents[3]
TOP_K = 5
MIN_RECALL = {"hybrid": 0.95, "dense": 0.8}
"""Hybrid (the configured mode) may miss at most one of the 22 questions; it found all 22
when this was written. Dense alone is the baseline that shows why hybrid is on: it found 19,
missing questions that pair a metric with a slice ("total sales by city"), where the
dimension card outranks the metric. Every miss is printed for diagnosis."""

CASES: list[tuple[str, CardLevel, str]] = [
    # level 3: metrics and dimensions
    ("what was GMV last month", CardLevel.MEMBER, "orders.gross_order_value"),
    ("total sales by city", CardLevel.MEMBER, "orders.revenue"),
    ("AOV trend this quarter", CardLevel.MEMBER, "orders.avg_order_value"),
    ("how many orders got cancelled", CardLevel.MEMBER, "orders.cancelled_orders"),
    ("discount given on orders", CardLevel.MEMBER, "orders.discounts"),
    ("orders split by payment method", CardLevel.MEMBER, "orders.payment_method"),
    ("fleet size by transporter", CardLevel.MEMBER, "vehicles.vehicle_count"),
    ("number of deliveries per channel", CardLevel.MEMBER, "shipments.shipment_count"),
    ("how much did we bill customers", CardLevel.MEMBER, "shipments.billed_value"),
    ("delivery charges collected", CardLevel.MEMBER, "shipments.delivery_charges"),
    ("delivery status breakdown", CardLevel.MEMBER, "shipments.app_status"),
    ("crates carried per trip", CardLevel.MEMBER, "trips.crates"),
    ("how many dark stores do we have", CardLevel.MEMBER, "fulfilment_centres.fc_count"),
    ("customers by segment", CardLevel.MEMBER, "customers.segment"),
    ("lifetime revenue per customer", CardLevel.MEMBER, "customers.lifetime_revenue"),
    # level 2: entities, against every unmodelled table too
    ("consignments sent last week", CardLevel.ENTITY, "shipments"),
    ("delivery runs from each hub", CardLevel.ENTITY, "trips"),
    ("trucks and vans", CardLevel.ENTITY, "vehicles"),
    ("list of FCs", CardLevel.ENTITY, "fulfilment_centres"),
    ("customer orders", CardLevel.ENTITY, "orders"),
    # level 1: domains
    ("fleet and last-mile delivery performance", CardLevel.DOMAIN, "operations"),
    ("sales to customers", CardLevel.DOMAIN, "sales"),
]


def _catalog_tables() -> list[ObjectSummary]:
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


@pytest.fixture(params=["hybrid", "dense"])
async def index(request: pytest.FixtureRequest) -> AsyncIterator[tuple[str, CardIndex]]:
    hybrid = request.param == "hybrid"
    settings = load_settings(
        REPO_ROOT / ".env.integration", environ={"VECTOR_HYBRID": str(hybrid).lower()}
    )
    vectors = build_vectors(settings)
    assert isinstance(vectors, QdrantVectorStore)
    collection = f"recall_{uuid4().hex[:10]}"
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    index = CardIndex(vectors, collection)
    result = await index.rebuild(build_cards(model, {"dw_ch": _catalog_tables()}))
    assert result.by_kind["table"] == len(TABLES) - len(model.entities)
    yield request.param, index
    await vectors._client.delete_collection(
        f"{settings.stores.vector_collection_prefix}{collection}"
    )
    await vectors.close()


async def test_card_search_recall(index: tuple[str, CardIndex]) -> None:
    mode, cards = index
    misses = []
    for question, level, expected in CASES:
        hits = await cards.search(question, top_k=TOP_K, level=level)
        refs = [h.ref for h in hits]
        if expected not in refs:
            misses.append(f"{question!r} -> wanted {expected}, got {refs}")
    recall = 1 - len(misses) / len(CASES)
    print(f"{mode} recall@{TOP_K} = {recall:.2f}", *misses, sep="\n")
    assert recall >= MIN_RECALL[mode], f"{mode} recall@{TOP_K} {recall:.2f}:\n" + "\n".join(misses)
