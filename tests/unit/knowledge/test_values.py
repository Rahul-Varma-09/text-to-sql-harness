"""P2.9: the value index. "Pune" resolves to the right column: an exact match, in a column of
the entity the question is about, read by a semantic dimension; rebuilding embeds only what
changed."""

from collections.abc import Sequence
from pathlib import Path

import pytest

from harness.core import (
    ColumnProfile,
    InMemorySemanticStore,
    InMemoryVectorStore,
    Scalar,
    VectorDocument,
)
from harness.knowledge import VALUES_COLLECTION, ValueIndex, ValueMatch
from harness.knowledge.values import indexable, mentions
from harness.semantic import (
    CardIndex,
    CardService,
    YamlSemanticStore,
    dimension_columns,
)
from testkit.catalogs import ingested_catalog
from testkit.seed import fake_tables

REPO = Path(__file__).resolve().parents[3]
SEED = fake_tables(
    [
        "silver.sz_vehicle",
        "silver.customer_master",
        "silver.sz_shipment",
        "silver.sz_fc_master",
        "silver.sz_employee",
    ]
)


class CountingVectors(InMemoryVectorStore):
    def __init__(self) -> None:
        super().__init__()
        self.embedded = 0

    async def upsert(self, collection: str, documents: Sequence[VectorDocument]) -> None:
        self.embedded += len(documents)
        await super().upsert(collection, documents)


@pytest.fixture
async def lab() -> tuple[ValueIndex, CountingVectors, dict[str, str]]:
    catalog = await ingested_catalog(SEED)
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    vectors = CountingVectors()
    index = ValueIndex(catalog, vectors, max_distinct=20)
    dimensions = dimension_columns(model)
    await index.rebuild(dimensions)
    return index, vectors, dimensions


def _where(matches: Sequence[ValueMatch]) -> list[tuple[str, str, str]]:
    return [(m.object, m.column, m.dimension) for m in matches]


def _profile(values: tuple[tuple[Scalar, int], ...], distinct: int) -> ColumnProfile:
    return ColumnProfile(
        column="c",
        null_fraction=0.0,
        distinct_estimate=distinct,
        top_values=values,
        sampled_rows=100,
    )


def test_only_low_cardinality_string_values_are_indexed() -> None:
    assert indexable(_profile((("Pune", 3), (" Delhi ", 2)), 2), 20) == [("Pune", 3), ("Delhi", 2)]
    assert indexable(_profile((("Pune", 3),), 21), 20) == []  # too many distinct values
    assert indexable(_profile(((1, 3), (0, 2)), 2), 20) == []  # flags and codes as numbers
    assert indexable(_profile((("Pune", 3), (7, 1)), 2), 20) == []  # not a string column
    assert indexable(_profile((("", 3), ("x" * 101, 1), ("ok", 1)), 3), 20) == [("ok", 1)]
    assert indexable(_profile((), 0), 20) == []


@pytest.mark.parametrize(
    ("text", "value", "found"),
    [
        ("trips from pune last week", "Pune", True),
        ("PUNE", "Pune", True),
        ("Punegaon depots", "Pune", False),
        ("paid by cash on delivery", "Cash On  Delivery", True),
        ("orders in navi-mumbai", "Mumbai", True),
        ("status out-for-delivery", "delivery", True),
        ("deliveries", "delivery", False),
    ],
)
def test_mentions_are_whole_words(text: str, value: str, found: bool) -> None:
    assert mentions(text, value) is found


async def test_pune_resolves_to_the_right_column(lab: tuple[ValueIndex, object, object]) -> None:
    index, _, _ = lab
    found = await index.resolve("Pune", top_k=50)
    anywhere = [m for m in found if m.exact]
    assert found[: len(anywhere)] == anywhere  # exact matches first
    assert {m.value for m in anywhere} == {"Pune"}
    modelled = [m for m in anywhere if m.dimension]
    assert anywhere[: len(modelled)] == modelled  # modelled columns before unmodelled ones
    assert {m.dimension for m in modelled} == {
        "customers.city",
        "fulfilment_centres.city",
        "shipments.customer_city",
        "vehicles.city",
    }
    assert ("silver.sz_employee", "city", "") in _where(anywhere)  # unmodelled, still found

    about_vehicles = await index.resolve("vehicles in Pune", entities={"vehicles"}, top_k=1)
    assert _where(about_vehicles) == [("silver.sz_vehicle", "city", "vehicles.city")]
    about_shipments = await index.resolve("Pune", entities=["shipments"], top_k=1)
    assert _where(about_shipments) == [
        ("silver.sz_shipment", "customer_city", "shipments.customer_city")
    ]
    only_modelled = await index.resolve("Pune", modelled_only=True, top_k=50)
    assert all(m.dimension for m in only_modelled)
    assert len([m for m in only_modelled if m.exact]) == 4
    assert await index.resolve("Pune", source="other", top_k=5) == []


async def test_exact_mentions_rank_before_near_matches(
    lab: tuple[ValueIndex, object, object],
) -> None:
    index, _, _ = lab
    found = await index.resolve("vehicles in Pune", top_k=50)
    exact = [m for m in found if m.exact]
    assert {m.value for m in exact} == {"Pune"}
    assert len(found) > len(exact)  # other values share a word with the question
    assert found[: len(exact)] == exact


async def test_rebuild_embeds_only_what_changed(
    lab: tuple[ValueIndex, CountingVectors, dict[str, str]],
) -> None:
    index, vectors, dimensions = lab
    before = await vectors.ids(VALUES_COLLECTION)
    vectors.embedded = 0
    again = await index.rebuild(dimensions)
    assert (again.embedded, again.removed, vectors.embedded) == (0, 0, 0)
    assert again.values == len(before)

    fewer = {k: v for k, v in dimensions.items() if v != "vehicles.city"}
    changed = await index.rebuild(fewer)  # vehicles.city is no longer modelled
    city_values = [i for i in before if i.startswith("dw_ch.silver.sz_vehicle.city=")]
    assert city_values
    assert changed.embedded == changed.removed == len(city_values)
    hits = await index.resolve("Pune", entities={"vehicles"}, top_k=50)
    vehicle_city = next(m for m in hits if (m.object, m.column) == ("silver.sz_vehicle", "city"))
    assert vehicle_city.dimension == ""


async def test_refreshed_with_the_cards() -> None:
    catalog = await ingested_catalog(SEED)
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    vectors = InMemoryVectorStore()
    service = CardService(
        InMemorySemanticStore(model),
        catalog,
        CardIndex(vectors),
        ValueIndex(catalog, vectors, max_distinct=20),
    )
    rebuilt = await service.refresh_all()
    assert rebuilt.values is not None
    assert rebuilt.values.columns > 0
    assert rebuilt.cards.cards > 0
    without = CardService(InMemorySemanticStore(model), catalog, CardIndex(vectors))
    assert (await without.refresh_all()).values is None
