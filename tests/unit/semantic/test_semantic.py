"""P2.5: the semantic model's shape, validation against the catalog (broken joins and unknown
columns are refused), and the service that only ever stores a model that validates."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from harness.core import (
    Aggregation,
    CatalogSource,
    Dimension,
    DimensionType,
    Entity,
    FakeClock,
    FilterOp,
    InMemoryAuditLog,
    InMemoryCatalogStore,
    InMemorySemanticStore,
    InMemorySourceAdapter,
    Join,
    JoinKey,
    Metric,
    MetricFilter,
    SemanticModel,
    Vocabulary,
)
from harness.knowledge import (
    Decision,
    DecisionItem,
    IngestionService,
    ProfileStage,
    RelationshipStage,
    ReviewQueue,
)
from harness.semantic import (
    EntityNotFoundError,
    Issue,
    SemanticService,
    SemanticValidationError,
    errors,
    validate,
)
from testkit.seed import fake_tables
from testkit.semantic import load_starter
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[3]
TABLES = (
    "silver.sz_fc_master",
    "silver.sz_trip",
    "silver.sz_vehicle",
    "silver.sz_items",
    "silver.sz_shipment",
    "silver.order_summary",
    "silver.customer_master",
)
SEED = fake_tables(TABLES)  # built once, outside the per-test timeout


@pytest.fixture
async def catalog() -> InMemoryCatalogStore:
    """What ingestion knows about the warehouse's six core tables, joins included."""
    catalog = InMemoryCatalogStore()
    clock = FakeClock(NOW)
    await catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch", engine="memory", display_name="W", created_at=NOW, updated_at=NOW
        )
    )
    await IngestionService(
        {"dw_ch": source_settings()},
        catalog,
        lambda sid, _: InMemorySourceAdapter(sid, SEED, clock=clock),
        clock,
        stages=[ProfileStage(200)],
        source_stages=[
            RelationshipStage(
                overlap_sample_rows=1000,
                min_overlap=0.9,
                min_confidence=0.5,
                query_log_lookback=timedelta(days=30),
                query_log_limit=10,
            )
        ],
        stale_after_s=60,
    ).run("dw_ch")
    return catalog


@pytest.fixture
async def starter() -> SemanticModel:
    """The repository's semantic model for the bronze/silver warehouse, nothing certified (a
    certification without its audit record is an error these tests don't plant)."""
    return await load_starter()


def _replace(model: SemanticModel, entity: Entity) -> SemanticModel:
    others = tuple(e for e in model.entities if e.name != entity.name)
    return model.model_copy(update={"entities": (*others, entity)})


def _codes(issues: list[Issue]) -> list[tuple[str, str, str | None, str | None]]:
    return [(i.severity, i.code, i.entity, i.member) for i in issues]


# ------------------------------------------------------------------ shape


def test_shape_rules() -> None:
    base = {
        "name": "trips",
        "source": "dw_ch",
        "table": "silver.sz_trip",
        "domain": "operations",
        "primary_key": "trip_id",
    }
    with pytest.raises(ValidationError, match="member names used twice: fc_code"):
        Entity.model_validate(
            base
            | {
                "dimensions": [{"name": "fc_code", "column": "fc_code", "type": "string"}],
                "metrics": [{"name": "fc_code", "aggregation": "count"}],
            }
        )
    with pytest.raises(ValidationError, match="joins itself"):
        Entity.model_validate(
            base | {"joins": [{"to": "trips", "keys": [{"column": "a", "to_column": "a"}]}]}
        )
    join = {"to": "fcs", "keys": [{"column": "a", "to_column": "a"}]}
    with pytest.raises(ValidationError, match="more than one join to fcs"):
        Entity.model_validate(base | {"joins": [join, join]})
    with pytest.raises(ValidationError, match="sum needs a column"):
        Metric(name="crates", aggregation=Aggregation.SUM)
    assert Metric(name="trip_count", aggregation=Aggregation.COUNT).column is None
    with pytest.raises(ValidationError):
        MetricFilter(dimension="status", op=FilterOp.BETWEEN, values=(1,))  # between takes two


async def test_starter_model_resolves_terms_and_join_paths(starter: SemanticModel) -> None:
    assert [e.name for e in starter.entities] == [
        "customers", "fulfilment_centres", "items", "orders", "shipments", "trips", "vehicles",
    ]  # fmt: skip
    assert sum(len(e.metrics) for e in starter.entities) == 22
    assert isinstance(starter.resolve(starter.vocabulary.terms["GMV"]), Metric)
    path = starter.join_path("shipments", "customers")
    assert path is not None
    assert [(s.entity, s.join.to) for s in path] == [
        ("shipments", "orders"),
        ("orders", "customers"),
    ]
    back = starter.join_path("vehicles", "fulfilment_centres")  # joins walk either way
    assert back is not None
    assert [(s.entity, s.join.to) for s in back] == [
        ("trips", "vehicles"),
        ("trips", "fulfilment_centres"),
    ]
    assert starter.join_path("customers", "nope") is None


# ------------------------------------------------------------------ validation


async def test_the_starter_model_validates_cleanly(
    starter: SemanticModel, catalog: InMemoryCatalogStore
) -> None:
    assert await validate(starter, catalog) == []


async def test_unknown_tables_and_columns(
    starter: SemanticModel, catalog: InMemoryCatalogStore
) -> None:
    trips = starter.entity("trips")
    assert trips is not None
    broken = trips.model_copy(
        update={
            "primary_key": "trip_uuid",
            "dimensions": (
                *trips.dimensions,
                Dimension(name="depot", column="depot_code", type=DimensionType.STRING),
            ),
            "metrics": (
                *trips.metrics,
                Metric(name="km", aggregation=Aggregation.SUM, column="distance_km"),
            ),
        }
    )
    issues = await validate(_replace(starter, broken), catalog)
    assert _codes(issues) == [
        ("error", "unknown_column", "trips", None),
        ("error", "unknown_column", "trips", "depot"),
        ("error", "unknown_column", "trips", "km"),
    ]
    assert issues[0].message == "primary key: silver.sz_trip has no column 'trip_uuid'"
    missing = trips.model_copy(update={"table": "silver.sz_trips_v2"})
    assert _codes(await validate(_replace(starter, missing), catalog)) == [
        ("error", "unknown_table", "trips", None)
    ]
    other = trips.model_copy(update={"source": "ops_ch"})
    assert ("error", "unknown_source", "trips", None) in _codes(
        await validate(_replace(starter, other), catalog)
    )


async def test_types_must_fit(starter: SemanticModel, catalog: InMemoryCatalogStore) -> None:
    shipments = starter.entity("shipments")
    assert shipments is not None
    wrong = shipments.model_copy(
        update={
            "dimensions": (
                *shipments.dimensions,
                Dimension(
                    name="delivered_on", column="delivery_month", type=DimensionType.TIME
                ),  # a number; text dates are parsed, so text would fit
            ),
            "metrics": (
                *shipments.metrics,
                Metric(name="channels", aggregation=Aggregation.SUM, column="channel"),
                Metric(
                    name="pending",
                    aggregation=Aggregation.COUNT,
                    filters=(
                        MetricFilter(dimension="state", op=FilterOp.EQUALS, values=("pending",)),
                    ),
                ),
            ),
        }
    )
    issues = await validate(_replace(starter, wrong), catalog)
    assert _codes(issues) == [
        ("error", "type_mismatch", "shipments", "channels"),
        ("error", "type_mismatch", "shipments", "delivered_on"),
        ("error", "unknown_dimension", "shipments", "pending"),
    ]
    assert issues[1].message.startswith("dimension delivered_on is time but delivery_month is")


async def test_broken_joins_are_refused(
    starter: SemanticModel, catalog: InMemoryCatalogStore
) -> None:
    shipments = starter.entity("shipments")
    assert shipments is not None

    def joins(*extra: Join) -> SemanticModel:
        return _replace(starter, shipments.model_copy(update={"joins": (*shipments.joins, *extra)}))

    cases = [
        (
            Join(to="drivers", keys=(JoinKey(column="driver_id", to_column="driver_id"),)),
            "joins 'drivers', which is not an entity",
        ),
        (
            Join(to="vehicles", keys=(JoinKey(column="vehicle_ref", to_column="vehicle_id"),)),
            "join to vehicles: no column silver.sz_shipment.vehicle_ref",
        ),
        (
            Join(to="customers", keys=(JoinKey(column="customer_id", to_column="customer_id"),)),
            # a String copy of an Int64 key: the values match only after a cast
            "join to customers: customer_id is",
        ),
    ]
    for join, message in cases:
        issues = errors(await validate(joins(join), catalog))
        assert [(i.code, i.entity) for i in issues] == [("broken_join", "shipments")]
        assert issues[0].message.startswith(message)


async def test_joins_must_be_backed_and_not_rejected(
    starter: SemanticModel, catalog: InMemoryCatalogStore
) -> None:
    vehicles = starter.entity("vehicles")
    assert vehicles is not None
    # cities match by name and type, but nothing inferred says vehicles join centres on city
    by_city = vehicles.model_copy(
        update={
            "joins": (
                Join(to="fulfilment_centres", keys=(JoinKey(column="city", to_column="city"),)),
            )
        }
    )
    issues = await validate(_replace(starter, by_city), catalog)
    assert _codes(issues) == [("warning", "unsupported_join", "vehicles", None)]

    # a reviewer rejects the trips -> vehicles relationship: the model's join is now broken
    queue = ReviewQueue(catalog, FakeClock(NOW))
    join = await catalog.find_artifact(
        "dw_ch", "relationship", "silver.sz_trip.vehicle_id->silver.sz_vehicle.vehicle_id"
    )
    assert join is not None
    await queue.decide(
        [DecisionItem(artifact_id=join.artifact_id, version=join.version)],
        Decision.REJECT,
        actor="user:s",
    )
    issues = await validate(starter, catalog)
    assert _codes(issues) == [("error", "broken_join", "trips", None)]
    assert issues[0].message == "join to vehicles on vehicle_id: a reviewer rejected this join"


async def test_vocabulary_and_ambiguous_terms(
    starter: SemanticModel, catalog: InMemoryCatalogStore
) -> None:
    vocabulary = Vocabulary(
        terms={
            **starter.vocabulary.terms,
            "NPS": "customers.nps",
            "sales": "shipments.billed_value",
        }
    )
    issues = await validate(starter.model_copy(update={"vocabulary": vocabulary}), catalog)
    assert [(i.code, i.message) for i in issues] == [
        (
            "ambiguous_term",
            "'sales' means more than one thing: orders.revenue, shipments.billed_value",
        ),
        (
            "unknown_reference",
            "vocabulary term 'NPS' means 'customers.nps', which is not an entity or member",
        ),
    ]


# ------------------------------------------------------------------ the service


async def test_only_a_valid_model_is_stored(
    starter: SemanticModel, catalog: InMemoryCatalogStore
) -> None:
    store = InMemorySemanticStore(starter)
    service = SemanticService(store, catalog, InMemoryAuditLog(), FakeClock(NOW))
    trips = await service.entity("trips")
    bad = trips.model_copy(update={"primary_key": "trip_uuid"})
    with pytest.raises(SemanticValidationError) as refused:
        await service.put_entity(bad, actor="user:steward")
    assert [i.code for i in refused.value.issues] == ["unknown_column"]
    assert (await store.load()).entity("trips") == trips  # nothing saved

    described = trips.model_copy(update={"description": "One row per trip."})
    assert await service.put_entity(described, actor="user:steward") == []
    assert (await service.entity("trips")).description == "One row per trip."

    certified = described.model_copy(
        update={
            "metrics": tuple(
                m.model_copy(update={"certified": True}) for m in described.metrics[:1]
            )
        }
    )
    with pytest.raises(SemanticValidationError) as refused:
        await service.put_entity(certified, actor="user:steward")
    assert [(i.code, i.member) for i in refused.value.issues] == [("certification", "trip_count")]


async def test_deletes_and_vocabulary_are_checked(
    starter: SemanticModel, catalog: InMemoryCatalogStore
) -> None:
    service = SemanticService(
        InMemorySemanticStore(starter), catalog, InMemoryAuditLog(), FakeClock(NOW)
    )
    with pytest.raises(SemanticValidationError, match="joins 'customers', which is not an entity"):
        await service.delete_entity("customers", actor="user:steward")  # orders still joins it
    with pytest.raises(EntityNotFoundError):
        await service.delete_entity("nope", actor="user:steward")
    with pytest.raises(SemanticValidationError, match=r"'customers\.nps'"):
        await service.put_vocabulary(
            Vocabulary(terms={"NPS": "customers.nps"}), actor="user:steward"
        )
    assert (
        await service.put_vocabulary(
            Vocabulary(terms={"GMV": "orders.gross_order_value"}), actor="user:steward"
        )
        == []
    )
    steps = await service.join_path("shipments", "customers")
    assert [s.join.to for s in steps] == ["orders", "customers"]
    with pytest.raises(EntityNotFoundError, match="no entity 'nope'"):
        await service.join_path("nope", "customers")


async def test_existing_breakage_elsewhere_does_not_block_a_change(
    starter: SemanticModel, catalog: InMemoryCatalogStore
) -> None:
    trips = starter.entity("trips")
    assert trips is not None
    store = InMemorySemanticStore(
        _replace(starter, trips.model_copy(update={"table": "silver.gone"}))
    )
    service = SemanticService(
        store, catalog, InMemoryAuditLog(), FakeClock(NOW)
    )  # trips is broken, as files edited by hand can be
    vehicles = await service.entity("vehicles")
    assert (
        await service.put_entity(
            vehicles.model_copy(update={"description": "Fleet."}), actor="user:steward"
        )
        == []
    )
    with pytest.raises(SemanticValidationError, match="no column 'depot'"):
        await service.put_entity(
            vehicles.model_copy(
                update={
                    "dimensions": (
                        Dimension(name="depot", column="depot", type=DimensionType.STRING),
                    )
                }
            ),
            actor="user:steward",
        )
    assert [i.code for i in errors(await service.issues())] == ["unknown_table"]  # still reported
