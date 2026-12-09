"""P2.8: three-level cards built from the starter semantic model and the ingested catalog,
and an index that always matches the cards exactly. Search quality on real embeddings is the
recall test in T3 (tests/integration/vector_qdrant)."""

from pathlib import Path

import pytest

from harness.core import InMemoryCatalogStore, InMemorySemanticStore, InMemoryVectorStore
from harness.semantic import (
    CARDS_COLLECTION,
    Card,
    CardIndex,
    CardKind,
    CardLevel,
    CardService,
    YamlSemanticStore,
    build_cards,
)
from testkit.catalogs import ingested_catalog
from testkit.seed import fake_tables
from testkit.semantic import load_starter

REPO = Path(__file__).resolve().parents[3]
MODELLED = [
    "silver.sz_fc_master",
    "silver.sz_trip",
    "silver.sz_vehicle",
    "silver.sz_items",
    "silver.sz_shipment",
    "silver.order_summary",
    "silver.customer_master",
]
UNMODELLED = ["silver.sz_trip_scan_data", "bronze.bz_trip"]
SEED = fake_tables(MODELLED + UNMODELLED)


@pytest.fixture
async def service() -> CardService:
    model = await load_starter()
    catalog: InMemoryCatalogStore = await ingested_catalog(SEED)
    return CardService(InMemorySemanticStore(model), catalog, CardIndex(InMemoryVectorStore()))


def _by_id(cards: list[Card]) -> dict[str, Card]:
    return {c.id: c for c in cards}


async def test_every_level_is_built(service: CardService) -> None:
    cards = _by_id(await service.cards())
    assert {c.ref for c in cards.values() if c.kind is CardKind.DOMAIN} == {"operations", "sales"}
    assert {c.ref for c in cards.values() if c.kind is CardKind.ENTITY} == {
        "fulfilment_centres", "trips", "vehicles", "shipments", "orders", "customers", "items",
    }  # fmt: skip
    assert {c.ref for c in cards.values() if c.kind is CardKind.TABLE} == {
        "dw_ch.silver.sz_trip_scan_data",
        "dw_ch.bronze.bz_trip",
    }  # modelled tables are covered by their entity
    metrics = [c for c in cards.values() if c.kind is CardKind.METRIC]
    assert len(metrics) == 22
    assert {c.level for c in cards.values()} == set(CardLevel)
    assert cards["metric:orders.revenue"].level is CardLevel.MEMBER
    assert cards["table:dw_ch.silver.sz_trip_scan_data"].level is CardLevel.ENTITY


async def test_cards_carry_words_synonyms_and_vocabulary(service: CardService) -> None:
    cards = _by_id(await service.cards())
    gmv = cards["metric:orders.gross_order_value"]
    assert "gross order value" in gmv.text  # spelled out for meaning
    assert "orders.gross_order_value" in gmv.text  # and exact for keywords
    assert "GMV" in gmv.text  # vocabulary term pointing at it
    assert "sum of order value" in gmv.text
    assert (gmv.domain, gmv.source, gmv.certified) == ("sales", "dw_ch", False)
    assert "fleet size" in cards["metric:vehicles.vehicle_count"].text  # synonym
    assert "FC" in cards["entity:fulfilment_centres"].text  # vocabulary term on an entity
    cancelled = cards["metric:orders.cancelled_orders"].text
    assert "count of rows where is cancelled equals 1" in cancelled
    sales = cards["domain:sales"].text
    assert "customers" in sales
    assert "orders" in sales
    assert "trips" not in sales


async def test_table_cards_use_ingested_descriptions_and_skip_removed() -> None:
    from harness.knowledge import ObjectSummary

    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    route = ObjectSummary.model_validate(
        {
            "object_id": "o1",
            "namespace": "silver",
            "name": "sz_trip_scan_data",
            "kind": "table",
            "columns": 3,
            "grouped_columns": 0,
            "described_columns": 0,
            "estimated_rows": 10,
            "description": "Crate scans recorded on each trip.",
            "removed": False,
            "last_seen_run": "r1",
        }
    )
    gone = route.model_copy(update={"object_id": "o2", "name": "sz_old", "removed": True})
    tables = [c for c in build_cards(model, {"dw_ch": [route, gone]}) if c.kind is CardKind.TABLE]
    assert [(c.ref, c.domain) for c in tables] == [("dw_ch.silver.sz_trip_scan_data", "")]
    assert "Crate scans recorded" in tables[0].text


async def test_certification_shows_on_member_entity_and_domain(service: CardService) -> None:
    trips = (await service._semantic.load()).entity("trips")
    assert trips is not None
    certified = trips.model_copy(
        update={
            "metrics": tuple(
                m.model_copy(update={"certified": m.name == "trip_count"}) for m in trips.metrics
            )
        }
    )
    await service._semantic.put_entity(certified)
    cards = _by_id(await service.cards())
    assert cards["metric:trips.trip_count"].certified
    assert "Certified." in cards["metric:trips.trip_count"].text
    assert not cards["metric:trips.crates"].certified
    assert cards["entity:trips"].certified
    assert cards["domain:operations"].certified
    assert not cards["domain:sales"].certified


async def test_rebuild_matches_the_cards_exactly(service: CardService) -> None:
    first = await service.refresh()
    vectors = service.index._vectors

    async def card_ids() -> set[str]:  # stored ids carry a content hash: card:ref#hash
        return {i.partition("#")[0] for i in await vectors.ids(CARDS_COLLECTION)}

    ids = await card_ids()
    assert first.cards == first.embedded == len(ids)
    assert first.removed == 0
    assert first.by_kind["metric"] == 22
    assert first.by_kind["domain"] == 2

    assert await service._semantic.delete_entity("customers")
    second = await service.refresh()
    after = await card_ids()
    gone = ids - after
    assert "entity:customers" in gone
    assert "metric:customers.customer_count" in gone
    assert second.removed >= len(gone)  # and the domain card that listed customers
    assert "table:dw_ch.silver.customer_master" in after  # now an unmodelled table
    assert second.embedded < second.cards  # only what changed
    again = await service.refresh()
    assert (again.embedded, again.removed) == (0, 0)  # idempotent: nothing re-embedded


async def test_a_certification_re_embeds_only_its_card(service: CardService) -> None:
    await service.refresh()
    model = await service._semantic.load()
    orders = model.entity("orders")
    assert orders is not None
    certified = tuple(
        m.model_copy(update={"certified": True}) if m.name == "order_count" else m
        for m in orders.metrics
    )
    await service._semantic.put_entity(orders.model_copy(update={"metrics": certified}))
    changed = await service.refresh()
    # the metric's card and the cards that mention certification, not all of them
    assert changed.embedded == changed.removed <= 3 < changed.cards
    (hit,) = [
        h
        for h in await service.index.search("order count", top_k=50)
        if h.ref == "orders.order_count"
    ]
    assert (hit.id, hit.certified) == ("metric:orders.order_count", True)


async def test_duplicate_card_ids_are_refused() -> None:
    card = Card(kind=CardKind.DOMAIN, ref="sales", title="sales", text="sales")
    with pytest.raises(ValueError, match="same id: domain:sales"):
        await CardIndex(InMemoryVectorStore()).rebuild([card, card])


async def test_search_filters_by_level_kind_and_domain(service: CardService) -> None:
    await service.refresh()
    index = service.index
    hits = await index.search("orders revenue", top_k=50)
    assert {h.level for h in hits} >= {CardLevel.DOMAIN, CardLevel.ENTITY, CardLevel.MEMBER}
    members = await index.search("orders revenue", top_k=50, level=CardLevel.MEMBER)
    assert members
    assert all(h.level is CardLevel.MEMBER for h in members)
    metrics = await index.search("orders revenue", top_k=50, kind=CardKind.METRIC, domain="sales")
    assert metrics
    assert all(h.kind is CardKind.METRIC and h.domain == "sales" for h in metrics)
    top = metrics[0]
    assert top.ref.startswith("orders.")
    assert top.title
    assert top.source == "dw_ch"
    assert await index.search("orders", top_k=5, domain="finance") == []
