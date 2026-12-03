"""Ingestion runs: only new or changed objects are processed; failures are retried; runs
don't overlap; secrets stay out of errors."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from harness.config import SourceSettings
from harness.core import (
    CatalogObject,
    CatalogSource,
    FakeClock,
    FakeTable,
    IngestRun,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
    ObjectRef,
    RunStatus,
    SourceAdapter,
)
from harness.knowledge import (
    IngestionService,
    ProfileStage,
    RunInProgressError,
    SourceNotRegisteredError,
    StageContext,
    is_excluded,
)
from harness.observability import Telemetry, Tracer
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
PASSWORD = "Sup3r-s3cret-pw"


def _source(password: str = "") -> SourceSettings:
    """A configured source; the adapter factory below is a fake, whatever the adapter name."""
    if not password:
        return source_settings()
    return source_settings(
        "clickhouse", host="ch", user="harness_ro", password=password, database="silver"
    )


def _table(name: str, *columns: tuple[str, str], rows: int = 3) -> FakeTable:
    cols = columns or (("id", "INTEGER"), ("city", "TEXT"))
    return FakeTable(
        name=name,
        columns=cols,
        rows=tuple(tuple(i if t == "INTEGER" else f"v{i}" for _, t in cols) for i in range(rows)),
    )


class Recording:
    """A stage that remembers which objects it saw, and can be told to fail on one."""

    name = "record"

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.fail_on: str | None = None
        self.block: asyncio.Event | None = None

    async def run(self, context: StageContext, obj: CatalogObject) -> None:
        if self.block is not None:
            await self.block.wait()
        if obj.object.ref.name == self.fail_on:
            raise RuntimeError(f"stage failed on {obj.object.ref.name}")
        self.seen.append(obj.object.ref.name)
        context.count("recorded")

    def take(self) -> list[str]:
        seen, self.seen = self.seen, []
        return seen


class World:
    """A source whose tables can change between runs."""

    def __init__(self, password: str = "") -> None:
        self.tables = [_table("sz_fc_master"), _table("sz_shipment"), _table("sz_trip")]
        self.clock = FakeClock(NOW)
        self.catalog = InMemoryCatalogStore()
        self.stage = Recording()
        self.broken = False
        self.service = IngestionService(
            {"dw_ch": _source(password)},
            self.catalog,
            self._adapter,
            self.clock,
            stages=[ProfileStage(sample_rows=100), self.stage],
            stale_after_s=1800,
        )

    def _adapter(self, source_id: str, settings: SourceSettings) -> SourceAdapter:
        if self.broken:
            password = settings.password.get_secret_value() if settings.password else ""
            raise ConnectionError(f"cannot reach {settings.user}:{password}@{settings.host}")
        return InMemorySourceAdapter(source_id, list(self.tables), clock=self.clock)

    async def register(self) -> None:
        await self.catalog.upsert_source(
            CatalogSource(
                source_id="dw_ch",
                engine="memory",
                display_name="Warehouse",
                created_at=NOW,
                updated_at=NOW,
            )
        )

    def replace(self, name: str, table: FakeTable) -> None:
        self.tables = [table if t.name == name else t for t in self.tables]


@pytest.fixture
async def world() -> World:
    w = World()
    await w.register()
    return w


async def test_first_run_processes_everything(world: World) -> None:
    summary = await world.service.run("dw_ch")
    assert world.stage.take() == ["sz_fc_master", "sz_shipment", "sz_trip"]
    assert summary.new == ("main.sz_fc_master", "main.sz_shipment", "main.sz_trip")
    assert summary.run.status is RunStatus.SUCCEEDED
    assert summary.run.stats == {
        "objects": 3, "new": 3, "changed": 0, "unchanged": 0, "removed": 0, "processed": 3,
        "llm_calls": 0, "profiled": 3, "recorded": 3,
    }  # fmt: skip
    orders = await world.catalog.get_object(
        "dw_ch", ObjectRef(namespace="main", name="sz_shipment")
    )
    assert orders is not None
    assert [p.profile.column for p in await world.catalog.get_profiles(orders.object_id)] == [
        "city",
        "id",
    ]


async def test_a_run_with_no_schema_change_processes_nothing(world: World) -> None:
    first = await world.service.run("dw_ch")
    world.stage.take()
    world.clock.advance(timedelta(hours=1))
    second = await world.service.run("dw_ch")
    assert world.stage.take() == []
    assert (second.processed, second.unchanged) == ((), 3)
    assert second.run.stats["llm_calls"] == 0
    assert second.run.schema_hash == first.run.schema_hash
    orders = await world.catalog.get_object(
        "dw_ch", ObjectRef(namespace="main", name="sz_shipment")
    )
    assert orders is not None
    assert (orders.first_seen_run, orders.last_seen_run) == (first.run.run_id, second.run.run_id)


async def test_only_the_changed_object_is_processed(world: World) -> None:
    first = await world.service.run("dw_ch")
    world.stage.take()
    world.replace(
        "sz_shipment",
        _table("sz_shipment", ("id", "INTEGER"), ("city", "TEXT"), ("amount", "REAL")),
    )
    summary = await world.service.run("dw_ch")
    assert world.stage.take() == ["sz_shipment"]
    assert (summary.changed, summary.unchanged) == (("main.sz_shipment",), 2)
    assert summary.run.schema_hash != first.run.schema_hash


async def test_more_rows_alone_is_not_a_change(world: World) -> None:
    await world.service.run("dw_ch")
    world.stage.take()
    world.replace("sz_shipment", _table("sz_shipment", rows=50))
    summary = await world.service.run("dw_ch")
    assert world.stage.take() == []
    orders = await world.catalog.get_object(
        "dw_ch", ObjectRef(namespace="main", name="sz_shipment")
    )
    assert orders is not None
    assert orders.object.estimated_rows == 50  # the catalog still learns the new size
    assert summary.unchanged == 3


async def test_new_and_dropped_objects(world: World) -> None:
    await world.service.run("dw_ch")
    world.stage.take()
    world.tables = [t for t in world.tables if t.name != "sz_trip"] + [_table("sz_vehicle")]
    summary = await world.service.run("dw_ch")
    assert world.stage.take() == ["sz_vehicle"]
    assert (summary.new, summary.removed) == (("main.sz_vehicle",), ("main.sz_trip",))
    live = [o.object.ref.name for o in await world.catalog.list_objects("dw_ch")]
    assert live == ["sz_fc_master", "sz_shipment", "sz_vehicle"]


async def test_force_processes_everything(world: World) -> None:
    await world.service.run("dw_ch")
    world.stage.take()
    summary = await world.service.run("dw_ch", force=True)
    assert world.stage.take() == ["sz_fc_master", "sz_shipment", "sz_trip"]
    assert (summary.new, summary.changed, summary.processed) == (
        (),
        (),
        ("main.sz_fc_master", "main.sz_shipment", "main.sz_trip"),
    )


async def test_a_failed_run_is_retried_exactly_where_it_stopped(world: World) -> None:
    world.stage.fail_on = "sz_shipment"
    with pytest.raises(RuntimeError, match="stage failed on sz_shipment"):
        await world.service.run("dw_ch")
    assert world.stage.take() == ["sz_fc_master"]
    failed = await world.catalog.latest_run("dw_ch")
    assert failed is not None
    assert failed.status is RunStatus.FAILED
    assert failed.error == "RuntimeError: stage failed on sz_shipment"
    assert failed.stats["processed"] == 1

    world.stage.fail_on = None
    retry = await world.service.run("dw_ch")
    assert world.stage.take() == ["sz_shipment", "sz_trip"]  # cities was finished; not redone
    assert retry.unchanged == 1


async def test_errors_never_carry_the_password() -> None:
    world = World(PASSWORD)
    await world.register()
    world.broken = True
    with pytest.raises(ConnectionError):
        await world.service.run("dw_ch")
    run = await world.catalog.latest_run("dw_ch")
    assert run is not None
    assert run.error == "ConnectionError: cannot reach harness_ro:***@ch"


async def test_the_source_must_be_registered() -> None:
    world = World()
    with pytest.raises(SourceNotRegisteredError, match="register source 'dw_ch'"):
        await world.service.run("dw_ch")
    with pytest.raises(SourceNotRegisteredError, match="not configured"):
        await world.service.run("ops_pg")


async def test_runs_of_one_source_do_not_overlap(world: World) -> None:
    world.stage.block = asyncio.Event()
    first = asyncio.create_task(world.service.run("dw_ch"))
    await asyncio.sleep(0)
    with pytest.raises(RunInProgressError):
        await world.service.run("dw_ch")
    world.stage.block.set()
    assert (await first).run.status is RunStatus.SUCCEEDED


async def test_a_running_run_elsewhere_blocks_until_stale(world: World) -> None:
    other = IngestRun(run_id="run-elsewhere", source_id="dw_ch", started_at=NOW)
    await world.catalog.add_run(other)
    with pytest.raises(RunInProgressError, match="has not finished"):
        await world.service.run("dw_ch")
    world.clock.advance(timedelta(seconds=1800))
    summary = await world.service.run("dw_ch")
    assert summary.run.status is RunStatus.SUCCEEDED
    abandoned = await world.catalog.get_run("run-elsewhere")
    assert abandoned is not None
    assert (abandoned.status, abandoned.error) == (
        RunStatus.FAILED,
        "abandoned: never finished within the job time limit",
    )


@pytest.fixture
def traced(telemetry: Telemetry) -> Tracer:
    return Tracer("knowledge", telemetry.provider)


async def test_runs_are_traced(traced: Tracer, spans: InMemorySpanExporter) -> None:
    world = World()
    await world.register()
    world.service = IngestionService(
        {"dw_ch": _source()}, world.catalog, world._adapter, world.clock,
        stages=[ProfileStage(100)], stale_after_s=60, tracer=traced,
    )  # fmt: skip
    await world.service.run("dw_ch")
    names = [s.name for s in spans.get_finished_spans()]
    assert names.count("knowledge.profile") == 3
    assert names[-1] == "knowledge.ingest"


# ------------------------------------------------------------------ excluded tables

DEFAULT_EXCLUDE = (
    "*_test", "*_test_*", "test_*",
    "*_bkp", "*_bkp_*", "bkp_*",
    "*_backup", "*_backup_*", "backup_*",
    "*_temp", "*_temp_*", "temp_*",
)  # fmt: skip


@pytest.mark.parametrize(
    ("name", "excluded"),
    [
        ("sz_items_test", True),
        ("SZ_ITEMS_TEST", True),  # case-insensitive
        ("test_orders", True),
        ("orders_test_2024", True),
        ("sz_trip_bkp", True),
        ("sz_trip_bkp_20261201", True),
        ("orders_backup", True),
        ("sz_items", False),
        ("contest_entries", False),  # "test" inside a word is not a test table
        ("sz_latest_orders", False),
        ("sz_trip_temp", True),
        ("temp_orders_2024", True),
        ("sz_temperature_log", False),  # "temp" inside a word is not a temp table
    ],
)
def test_test_and_backup_tables_are_excluded(name: str, excluded: bool) -> None:
    assert is_excluded(ObjectRef(namespace="silver", name=name), DEFAULT_EXCLUDE) is excluded


def test_patterns_can_name_the_database() -> None:
    ref = ObjectRef(namespace="scratch", name="orders")
    assert is_excluded(ref, ("scratch.*",))
    assert not is_excluded(ref, ())
    assert not is_excluded(ObjectRef(namespace="silver", name="orders"), ("scratch.*",))


async def test_runs_skip_excluded_tables_and_retire_ones_already_catalogued(world: World) -> None:
    world.tables.append(_table("sz_items_test"))
    first = await world.service.run("dw_ch")  # no exclusions yet: catalogued like any table
    assert "main.sz_items_test" in first.new

    world.service = IngestionService(
        {"dw_ch": _source()},
        world.catalog,
        world._adapter,
        world.clock,
        stages=[ProfileStage(sample_rows=100), world.stage],
        stale_after_s=1800,
        exclude=DEFAULT_EXCLUDE,
    )
    world.tables.append(_table("sz_trip_bkp"))
    world.clock.advance(timedelta(minutes=5))
    second = await world.service.run("dw_ch")
    assert second.removed == ("main.sz_items_test",)  # retired from the catalog
    assert second.new == ()  # the backup never entered it
    assert second.run.stats["excluded"] == 2
    live = [o.object.ref.name for o in await world.catalog.list_objects("dw_ch")]
    assert live == ["sz_fc_master", "sz_shipment", "sz_trip"]
