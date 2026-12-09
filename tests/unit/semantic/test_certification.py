"""P2.7: only the owning Domain Head certifies; certifications lapse when what they vouch for
changes; every change is audited, and certification not on record is flagged."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.core import (
    Aggregation,
    Entity,
    FakeClock,
    InMemoryAuditLog,
    InMemoryCatalogStore,
    InMemorySemanticStore,
    SemanticModel,
    Vocabulary,
)
from harness.semantic import (
    ENTITY_DELETE,
    ENTITY_PUT,
    METRIC_CERTIFY,
    METRIC_DECERTIFY,
    VOCABULARY_PUT,
    CertificationDeniedError,
    EntityNotFoundError,
    SemanticService,
    SemanticValidationError,
)
from testkit.catalogs import ingested_catalog
from testkit.seed import fake_tables
from testkit.semantic import load_starter

NOW = datetime(2026, 12, 2, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[3]
SEED = fake_tables(
    [
        "silver.sz_fc_master",
        "silver.sz_trip",
        "silver.sz_vehicle",
        "silver.sz_items",
        "silver.sz_shipment",
        "silver.order_summary",
        "silver.customer_master",
    ]
)
OPS_HEAD = frozenset({"operations"})
SALES_HEAD = frozenset({"sales"})


class Lab:
    def __init__(self, model: SemanticModel, catalog: InMemoryCatalogStore) -> None:
        self.store = InMemorySemanticStore(model)
        self.audit = InMemoryAuditLog()
        self.clock = FakeClock(NOW)
        self.service = SemanticService(self.store, catalog, self.audit, self.clock)

    async def certified(self, ref: str) -> bool:
        entity, _, metric = ref.partition(".")
        found = (await self.store.load()).entity(entity)
        assert found is not None
        member = found.metric(metric)
        assert member is not None
        return member.certified


@pytest.fixture
async def lab() -> Lab:
    model = await load_starter()  # nothing certified: each test certifies what it needs
    return Lab(model, await ingested_catalog(SEED))


async def test_only_the_owning_domain_head_certifies(lab: Lab) -> None:
    with pytest.raises(CertificationDeniedError, match="belongs to the operations domain"):
        await lab.service.certify(
            "trips", "trip_count", certified=True, actor="user:sales-head", domains=SALES_HEAD
        )
    with pytest.raises(CertificationDeniedError):
        await lab.service.certify(
            "trips", "trip_count", certified=True, actor="user:steward", domains=frozenset()
        )
    assert not await lab.certified("trips.trip_count")
    assert await lab.audit.entries() == ()  # refusals change nothing and record nothing

    metric = await lab.service.certify(
        "trips",
        "trip_count",
        certified=True,
        actor="user:ops-head",
        domains=OPS_HEAD,
        note="matches the daily ops report",
    )
    assert metric.certified
    assert await lab.certified("trips.trip_count")
    (entry,) = await lab.audit.entries()
    assert (entry.actor, entry.action, entry.subject, entry.note, entry.at) == (
        "user:ops-head",
        METRIC_CERTIFY,
        "trips.trip_count",
        "matches the daily ops report",
        NOW,
    )
    assert entry.details == {
        "definition": {"aggregation": "count", "column": None, "filters": []},
        "domain": "operations",
    }
    assert [i.code for i in await lab.service.issues()] == []  # on record

    await lab.service.certify(
        "trips", "trip_count", certified=True, actor="user:ops-head", domains=OPS_HEAD
    )
    assert len(await lab.audit.entries()) == 1  # already certified: no new entry
    await lab.service.certify(
        "trips", "trip_count", certified=False, actor="user:ops-head", domains=OPS_HEAD
    )
    assert not await lab.certified("trips.trip_count")
    assert (await lab.audit.entries())[0].action == METRIC_DECERTIFY


async def test_a_broken_entity_cannot_be_certified(lab: Lab) -> None:
    trips = await lab.service.entity("trips")
    await lab.store.put_entity(trips.model_copy(update={"primary_key": "trip_uuid"}))  # by hand
    with pytest.raises(SemanticValidationError, match="no column 'trip_uuid'"):
        await lab.service.certify(
            "trips", "trip_count", certified=True, actor="user:ops-head", domains=OPS_HEAD
        )


async def test_certification_holds_until_its_definition_changes(lab: Lab) -> None:
    for metric in ("crates", "trip_count"):
        await lab.service.certify(
            "trips", metric, certified=True, actor="user:ops-head", domains=OPS_HEAD
        )
    trips = await lab.service.entity("trips")

    described = trips.model_copy(
        update={
            "metrics": tuple(
                m.model_copy(update={"description": f"{m.name}, as reported"})
                for m in trips.metrics
            )
        }
    )
    await lab.service.put_entity(described, actor="user:steward", note="wording")
    assert await lab.certified("trips.crates")
    assert await lab.certified("trips.trip_count")

    redefined = described.model_copy(
        update={
            "metrics": tuple(
                m.model_copy(update={"aggregation": Aggregation.MAX}) if m.name == "crates" else m
                for m in described.metrics
            )
        }
    )
    await lab.service.put_entity(redefined, actor="user:steward", note="peak crates, not total")
    assert not await lab.certified("trips.crates")  # its definition changed: lapsed
    assert await lab.certified("trips.trip_count")
    put = (await lab.audit.entries(subject="trips"))[0]
    assert (put.action, put.actor, put.note, put.details["lapsed"]) == (
        ENTITY_PUT,
        "user:steward",
        "peak crates, not total",
        ["crates"],
    )
    before = Entity.model_validate(put.details["before"])
    after = Entity.model_validate(put.details["after"])
    assert [m.aggregation for m in (before.metric("crates"), after.metric("crates")) if m] == [
        Aggregation.SUM,
        Aggregation.MAX,
    ]

    current = await lab.service.entity("trips")  # re-read: crates' certification lapsed
    moved = current.model_copy(update={"domain": "sales"})  # a new owner certifies again
    await lab.service.put_entity(moved, actor="user:steward")
    assert not await lab.certified("trips.trip_count")
    assert (await lab.audit.entries(subject="trips"))[0].details["lapsed"] == ["trip_count"]


async def test_saving_never_grants_certification(lab: Lab) -> None:
    orders = await lab.service.entity("orders")
    granted = orders.model_copy(
        update={"metrics": tuple(m.model_copy(update={"certified": True}) for m in orders.metrics)}
    )
    with pytest.raises(SemanticValidationError) as refused:
        await lab.service.put_entity(granted, actor="user:sales-head")
    assert {i.code for i in refused.value.issues} == {"certification"}
    assert await lab.audit.entries() == ()


async def test_certification_must_be_on_record(lab: Lab) -> None:
    orders = await lab.service.entity("orders")
    hand_edited = orders.model_copy(
        update={
            "metrics": tuple(
                m.model_copy(update={"certified": m.name == "revenue"}) for m in orders.metrics
            )
        }
    )
    await lab.store.put_entity(hand_edited)  # someone set certified: true in the file
    issues = await lab.service.issues()
    assert [(i.code, i.entity, i.member) for i in issues] == [
        ("certification_not_on_record", "orders", "revenue")
    ]

    await lab.service.certify(
        "orders", "revenue", certified=True, actor="user:sales-head", domains=SALES_HEAD
    )
    assert await lab.service.issues() == []
    revenue = (await lab.service.entity("orders")).metric("revenue")
    assert revenue is not None
    changed = hand_edited.model_copy(
        update={
            "metrics": tuple(
                m.model_copy(update={"column": "order_value"}) if m.name == "revenue" else m
                for m in hand_edited.metrics
            )
        }
    )
    await lab.store.put_entity(changed)  # the definition edited by hand, still marked certified
    assert [i.code for i in await lab.service.issues()] == ["certification_not_on_record"]


async def test_every_change_is_audited(lab: Lab) -> None:
    vehicles = await lab.service.entity("vehicles")
    await lab.service.put_entity(
        vehicles.model_copy(update={"description": "The fleet."}), actor="user:a"
    )
    await lab.service.put_vocabulary(
        Vocabulary(terms={"fleet": "vehicles"}), actor="user:b", note="ops term"
    )
    trips = await lab.service.entity("trips")
    await lab.service.put_entity(
        trips.model_copy(update={"joins": tuple(j for j in trips.joins if j.to != "vehicles")}),
        actor="user:a",
    )
    await lab.service.put_vocabulary(Vocabulary(), actor="user:b")
    await lab.service.delete_entity("vehicles", actor="user:c", note="moved to the fleet model")
    trail = await lab.service.audit_trail()
    assert [(e.action, e.subject, e.actor) for e in trail][::-1] == [
        (ENTITY_PUT, "vehicles", "user:a"),
        (VOCABULARY_PUT, "vocabulary", "user:b"),
        (ENTITY_PUT, "trips", "user:a"),
        (VOCABULARY_PUT, "vocabulary", "user:b"),
        (ENTITY_DELETE, "vehicles", "user:c"),
    ]
    deleted = trail[0]
    assert deleted.note == "moved to the fleet model"
    before = deleted.details["before"]
    assert isinstance(before, dict)
    assert before["description"] == "The fleet."
    assert trail[3].details == {
        "before": {
            "terms": {
                "GMV": "orders.gross_order_value",
                "AOV": "orders.avg_order_value",
                "FC": "fulfilment_centres",
                "billed value": "shipments.billed_value",
            }
        },
        "after": {"terms": {"fleet": "vehicles"}},
    }


async def test_many_metrics_are_certified_in_one_go(lab: Lab) -> None:
    refs = [("trips", "trip_count"), ("trips", "crates"), ("vehicles", "vehicle_count")]
    done = await lab.service.certify_many(
        [*refs, ("trips", "trip_count")],  # a repeat counts once
        certified=True,
        actor="user:ops-head",
        domains=OPS_HEAD,
        note="reviewed together",
    )
    assert [(m.name, m.certified) for m in done] == [
        ("trip_count", True),
        ("crates", True),
        ("vehicle_count", True),
    ]
    assert all([await lab.certified(f"{e}.{m}") for e, m in refs])
    entries = await lab.audit.entries(action_prefix=METRIC_CERTIFY)
    assert sorted(e.subject for e in entries) == sorted(f"{e}.{m}" for e, m in refs)
    assert {e.note for e in entries} == {"reviewed together"}
    assert not [i for i in await lab.service.issues() if i.code == "certification_not_on_record"]

    again = await lab.service.certify_many(
        refs, certified=True, actor="user:ops-head", domains=OPS_HEAD
    )
    assert len(again) == 3
    assert len(await lab.audit.entries(action_prefix=METRIC_CERTIFY)) == 3  # nothing to redo

    await lab.service.certify_many(
        refs[:2], certified=False, actor="user:ops-head", domains=OPS_HEAD
    )
    assert [await lab.certified(f"{e}.{m}") for e, m in refs] == [False, False, True]
    assert len(await lab.audit.entries(action_prefix=METRIC_DECERTIFY)) == 2


async def test_a_batch_is_all_or_nothing(lab: Lab) -> None:
    mixed = [("trips", "trip_count"), ("orders", "order_count")]  # operations, then sales
    with pytest.raises(CertificationDeniedError, match=r"orders\.order_count belongs to the sales"):
        await lab.service.certify_many(
            mixed, certified=True, actor="user:ops-head", domains=OPS_HEAD
        )
    with pytest.raises(CertificationDeniedError, match="1 more outside your domains"):
        await lab.service.certify_many(
            [("orders", "order_count"), ("customers", "customer_count")],
            certified=True,
            actor="user:ops-head",
            domains=OPS_HEAD,
        )
    with pytest.raises(EntityNotFoundError, match="has no metric 'nope'"):
        await lab.service.certify_many(
            [("trips", "trip_count"), ("trips", "nope")],
            certified=True,
            actor="user:ops-head",
            domains=OPS_HEAD,
        )
    assert not await lab.certified("trips.trip_count")
    assert not await lab.audit.entries(action_prefix=METRIC_CERTIFY)
