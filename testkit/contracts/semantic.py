"""SemanticStore contract: entities and the vocabulary round-trip, by name."""

import pytest

from harness.core import (
    Aggregation,
    Dimension,
    DimensionType,
    Entity,
    Join,
    JoinKey,
    Metric,
    SemanticStore,
    Vocabulary,
)


def entity(name: str = "trips", source: str = "dw_ch", **changes: object) -> Entity:
    values: dict[str, object] = {
        "name": name,
        "source": source,
        "table": f"silver.sz_{name}",
        "domain": "operations",
        "primary_key": "id",
        "dimensions": (Dimension(name="fc_code", column="fc_code", type=DimensionType.STRING),),
        "metrics": (Metric(name="trip_count", aggregation=Aggregation.COUNT),),
    }
    return Entity.model_validate({**values, **changes})


class SemanticStoreContract:
    @pytest.fixture
    def store(self) -> SemanticStore:
        raise NotImplementedError("override the store fixture")

    async def test_starts_empty(self, store: SemanticStore) -> None:
        model = await store.load()
        assert (model.entities, model.vocabulary.terms) == ((), {})

    async def test_entities_round_trip_by_name(self, store: SemanticStore) -> None:
        trips = entity(
            "trips",
            synonyms=("delivery runs",),
            joins=(Join(to="fcs", keys=(JoinKey(column="fc_code", to_column="fc_code"),)),),
        )
        await store.put_entity(trips)
        await store.put_entity(entity("fcs"))
        model = await store.load()
        assert [e.name for e in model.entities] == ["fcs", "trips"]  # sorted by name
        assert model.entity("trips") == trips

    async def test_put_replaces_and_delete_removes(self, store: SemanticStore) -> None:
        await store.put_entity(entity("trips"))
        changed = entity("trips", description="One row per trip.")
        await store.put_entity(changed)
        assert (await store.load()).entities == (changed,)
        moved = entity("trips", source="ops_ch")  # an entity can move to another source
        await store.put_entity(moved)
        assert (await store.load()).entities == (moved,)
        assert await store.delete_entity("trips") is True
        assert await store.delete_entity("trips") is False
        assert (await store.load()).entities == ()

    async def test_vocabulary_round_trips(self, store: SemanticStore) -> None:
        vocabulary = Vocabulary(
            terms={"GMV": "orders.gross_order_value", "FC": "fulfilment_centres"}
        )
        await store.put_vocabulary(vocabulary)
        assert (await store.load()).vocabulary == vocabulary
