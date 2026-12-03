"""Relationship inference on synthetic schemas with known joins: each kind of evidence, the
traps (shared names, wrong types, disjoint values, ambiguous directions), and scoring."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.core import (
    CatalogSource,
    FakeClock,
    FakeTable,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
    ObjectRef,
    QueryLogEntry,
)
from harness.knowledge import (
    IngestionService,
    ProfileStage,
    RelationshipStage,
    noisy_or,
    score,
)
from harness.knowledge.relationships import Signal, owner_of, query_log_score, singular
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
IDS = tuple(range(1, 41))


def _table(
    name: str, columns: dict[str, str], rows: list[tuple[object, ...]], **kw: object
) -> FakeTable:
    return FakeTable(name=name, columns=tuple(columns.items()), rows=tuple(rows), **kw)  # type: ignore[arg-type]


def world() -> list[FakeTable]:
    users = _table("users", {"id": "INTEGER", "email": "TEXT"}, [(i, f"u{i}@x.in") for i in IDS])
    accounts = _table(
        "accounts",
        {"account_id": "INTEGER", "owner_id": "INTEGER", "plan": "TEXT"},
        [(i, i, "basic") for i in IDS],
        primary_key=("account_id",),
    )
    orders = _table(
        "orders",
        {
            "order_id": "INTEGER",
            "user_id": "INTEGER",  # -> users.id: the entity is named, the key is just "id"
            "account_id": "INTEGER",  # -> accounts.account_id: same name as its key
            "buyer_ref": "INTEGER",  # -> users.id: only the query log says so
            "referrer_order_id": "INTEGER",  # -> orders.order_id: ends with the key
            "legacy_code_id": "INTEGER",  # looks like a key, points nowhere
            "name": "TEXT",
        },
        [
            (
                i,
                IDS[i % 40],
                IDS[(i * 7) % 40],
                IDS[(i * 3) % 40],
                (i - 1) or None,
                900 + i,
                f"o{i}",
            )
            for i in range(1, 121)
        ],
        primary_key=("order_id",),
        nullable=frozenset({"referrer_order_id"}),
    )
    invoices = _table(
        "invoices",
        {"invoice_id": "INTEGER", "order_id": "TEXT"},  # a text copy of an integer key
        [(i, str(i)) for i in range(1, 61)],
        primary_key=("invoice_id",),
    )
    archive = _table(
        "archive",
        {"archive_id": "INTEGER", "account_id": "INTEGER"},  # same name, other id space
        [(i, 5000 + i) for i in range(1, 31)],
        primary_key=("archive_id",),
    )
    regions = _table(
        "regions", {"region_id": "INTEGER"}, [(i,) for i in range(1, 6)], primary_key=("region_id",)
    )
    old_regions = _table(
        "old_regions",
        {"region_id": "INTEGER"},
        [(i,) for i in range(1, 6)],
        primary_key=("region_id",),
    )
    shops = _table(
        "shops",
        {"shop_id": "INTEGER", "region_id": "INTEGER"},  # two objects own region_id: ambiguous
        [(i, 1 + i % 5) for i in range(1, 11)],
        primary_key=("shop_id",),
    )
    return [users, accounts, orders, invoices, archive, regions, old_regions, shops]


QUERY_LOG = (
    "SELECT * FROM orders o JOIN users u ON u.id = o.buyer_ref",
    "SELECT u.email FROM users u, orders o WHERE o.buyer_ref = u.id AND o.order_id = 3",
    "SELECT * FROM users u JOIN accounts a ON a.account_id = u.id",  # key to key: no direction
)


class Lab:
    def __init__(self, tables: list[FakeTable], log: tuple[str, ...] = ()) -> None:
        self.tables = tables
        self.catalog = InMemoryCatalogStore()
        self.clock = FakeClock(NOW)
        self.log = tuple(
            QueryLogEntry(statement=s, executed_at=NOW - timedelta(days=1), duration_ms=5)
            for s in log
        )
        self.service = IngestionService(
            {"s": source_settings()},
            self.catalog,
            lambda sid, _: InMemorySourceAdapter(
                sid, self.tables, clock=self.clock, query_log=self.log
            ),
            self.clock,
            stages=[ProfileStage(1000)],
            source_stages=[
                RelationshipStage(
                    overlap_sample_rows=1000,
                    min_overlap=0.9,
                    min_confidence=0.5,
                    query_log_lookback=timedelta(days=30),
                    query_log_limit=100,
                )
            ],
            stale_after_s=60,
        )

    async def start(self) -> None:
        await self.catalog.upsert_source(
            CatalogSource(
                source_id="s", engine="memory", display_name="S", created_at=NOW, updated_at=NOW
            )
        )

    async def evidence(self) -> dict[str, set[str]]:
        found = {}
        for artifact in await self.catalog.list_artifacts("s", kind="relationship"):
            (*_, last) = await self.catalog.artifact_history(artifact.artifact_id)
            found[artifact.subject] = {e.kind for e in last.evidence}
        return found


@pytest.fixture
async def lab() -> Lab:
    lab = Lab(world(), QUERY_LOG)
    await lab.start()
    return lab


async def test_finds_exactly_the_known_joins(lab: Lab) -> None:
    summary = await lab.service.run("s")
    assert await lab.evidence() == {
        "main.orders.user_id->main.users.id": {"entity_name", "value_overlap"},
        "main.orders.account_id->main.accounts.account_id": {"name_match", "value_overlap"},
        "main.orders.buyer_ref->main.users.id": {"query_log_join", "value_overlap"},
        "main.orders.referrer_order_id->main.orders.order_id": {"name_suffix", "value_overlap"},
    }
    stats = summary.run.stats
    assert stats["relationships_rejected"] == 1  # archive.account_id: values don't overlap
    assert stats["joins_ambiguous"] == 1  # users.id = accounts.account_id
    assert stats["query_log_statements"] == 3


async def test_payload_and_confidence(lab: Lab) -> None:
    await lab.service.run("s")
    artifact = await lab.catalog.find_artifact(
        "s", "relationship", "main.orders.buyer_ref->main.users.id"
    )
    assert artifact is not None
    assert artifact.payload == {
        "from": {"object": "main.orders", "column": "buyer_ref"},
        "to": {"object": "main.users", "column": "id"},
        "cardinality": "many_to_one",
        "join": "main.orders.buyer_ref = main.users.id",
    }
    assert artifact.confidence == round(noisy_or([0.75, 0.5]), 4)  # two statements, full overlap
    (revision,) = await lab.catalog.artifact_history(artifact.artifact_id)
    overlap = next(e for e in revision.evidence if e.kind == "value_overlap")
    assert overlap.score == 1.0
    assert overlap.details["detail"] == "40 of 40 sampled distinct values are in the parent"


async def test_declared_keys_need_no_name_or_log() -> None:
    users = _table("users", {"id": "INTEGER"}, [(i,) for i in IDS])
    orders = _table(
        "orders",
        {"order_id": "INTEGER", "placed_by": "INTEGER"},
        [(i, IDS[i % 40]) for i in range(1, 50)],
        primary_key=("order_id",),
        foreign_keys=((("placed_by",), "users", ("id",)),),
    )
    lab = Lab([users, orders])
    await lab.start()
    await lab.service.run("s")
    assert await lab.evidence() == {
        "main.orders.placed_by->main.users.id": {"declared_fk", "value_overlap"}
    }


async def test_one_to_one_cardinality() -> None:
    users = _table("users", {"user_id": "INTEGER"}, [(i,) for i in IDS], primary_key=("user_id",))
    profiles = _table(
        "profiles",
        {"profile_id": "INTEGER", "user_id": "INTEGER"},
        [(i, i) for i in IDS],
        primary_key=("profile_id",),
    )
    lab = Lab([users, profiles])
    await lab.start()
    await lab.service.run("s")
    artifact = await lab.catalog.find_artifact(
        "s", "relationship", "main.profiles.user_id->main.users.user_id"
    )
    assert artifact is not None
    assert artifact.payload["cardinality"] == "one_to_one"


def test_scoring() -> None:
    name = [Signal("name_match", 0.6, "")]
    full = Signal("value_overlap", 1.0, "")
    partial = Signal("value_overlap", 0.5, "")
    assert score(name, None, min_overlap=0.9).confidence == 0.6
    assert score(name, full, min_overlap=0.9).confidence == 0.8  # 1 - 0.4 * 0.5
    demoted = score(name, partial, min_overlap=0.9)
    assert (demoted.confidence, demoted.demoted) == (0.3, True)
    assert noisy_or([]) == 0.0
    assert noisy_or([0.5, 0.5]) == 0.75
    assert [query_log_score(n) for n in (1, 2, 3, 10)] == [0.5, 0.75, 0.875, 0.9]


@pytest.mark.parametrize(
    ("plural", "single"),
    [
        ("categories", "category"),
        ("cities", "city"),
        ("addresses", "address"),
        ("boxes", "box"),
        ("orders", "order"),
        ("status", "status"),
        ("analysis", "analysis"),
        ("glass", "glass"),
    ],
)
def test_singular(plural: str, single: str) -> None:
    assert singular(plural) == single


def test_a_key_belongs_to_the_original_not_its_working_copies() -> None:
    """When ingestion still sees copies (no INGEST_EXCLUDE_TABLES match), a key name shared
    by a table and its copies belongs to the table; with two originals, to nobody."""
    trip, temp, numbered = (
        ObjectRef(namespace="silver", name=n) for n in ("sz_trip", "sz_trip_temp", "sz_trip_01")
    )
    assert owner_of([temp, trip, numbered]) == trip
    assert owner_of([temp]) == temp  # the only one holding the key
    other = ObjectRef(namespace="silver", name="sz_trip_summary")
    assert owner_of([trip, other, temp]) is None  # two originals: left to other evidence
