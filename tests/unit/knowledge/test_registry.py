"""SourceRegistry: configured vs registered sources, validation, connection tests, and
secrets never leaving the service."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from harness.config import SourceSettings
from harness.core import (
    ConnectionCheck,
    FakeClock,
    IngestRun,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
    SourceAdapter,
)
from harness.knowledge import SourceNotConfiguredError, SourceRegistry
from testkit.sources import source_settings

PASSWORD = "Sup3r-s3cret-pw"
LOGIN = f"harness_ro:{PASSWORD}@ch.internal:8123"
"""How drivers sometimes quote a connection in their errors."""
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

SOURCES = {
    "dw_ch": source_settings(
        "clickhouse",
        host="ch.internal",
        port="8123",
        user="harness_ro",
        password=PASSWORD,
        database="silver,bronze",
        role="harness_ro",
    ),
    "events_cass": source_settings("cassandra", analytics_route="dw_ch"),
}


class _Leaky:
    """An adapter whose failures quote the password, as real drivers sometimes do."""

    def __init__(self, behaviour: str) -> None:
        self.behaviour = behaviour

    async def test_connection(self) -> ConnectionCheck:
        if self.behaviour == "raise":
            raise ConnectionError(f"could not connect to {LOGIN}: password {PASSWORD} rejected")
        if self.behaviour == "hang":
            await asyncio.sleep(10)
        if self.behaviour == "bad":
            return ConnectionCheck(ok=False, detail=f"auth failed for {LOGIN}")
        return ConnectionCheck(ok=True, detail="ClickHouse 25.8, 20 tables")


def _registry(
    behaviour: str = "ok", clock: FakeClock | None = None
) -> tuple[SourceRegistry, InMemoryCatalogStore]:
    catalog = InMemoryCatalogStore()

    def factory(source_id: str, settings: SourceSettings) -> SourceAdapter:
        if behaviour == "construct":
            raise ValueError(f"bad connection {LOGIN}")
        return _Leaky(behaviour)  # type: ignore[return-value]

    registry = SourceRegistry(
        SOURCES, catalog, factory, clock or FakeClock(NOW), connect_timeout_s=0.05
    )
    return registry, catalog


async def test_lists_configured_sources_without_the_password() -> None:
    registry, _ = _registry()
    views = {v.source_id: v for v in await registry.list()}
    assert set(views) == {"events_cass", "dw_ch"}
    sales = views["dw_ch"]
    assert (sales.host, sales.port, sales.user, sales.database, sales.secure) == (
        "ch.internal",
        8123,
        "harness_ro",
        ("silver", "bronze"),
        False,
    )
    assert PASSWORD not in sales.model_dump_json()
    assert (sales.configured, sales.registered, sales.adapter, sales.db_role) == (
        True,
        False,
        "clickhouse",
        "harness_ro",
    )
    assert (views["events_cass"].host, views["events_cass"].database) == (None, ())
    assert views["events_cass"].analytics_route == "dw_ch"


async def test_register_and_reregister() -> None:
    clock = FakeClock(NOW)
    registry, catalog = _registry(clock=clock)
    first = await registry.register("dw_ch", "Warehouse (ClickHouse)", "Orders and payments")
    assert (first.registered, first.display_name, first.registered_at) == (
        True,
        "Warehouse (ClickHouse)",
        NOW,
    )
    stored = await catalog.get_source("dw_ch")
    assert stored is not None
    assert stored.engine == "clickhouse"

    clock.advance(timedelta(hours=1))
    again = await registry.register("dw_ch", "Warehouse")
    assert (again.display_name, again.description) == ("Warehouse", "")
    assert (again.registered_at, again.updated_at) == (NOW, NOW + timedelta(hours=1))


async def test_view_includes_the_latest_run() -> None:
    registry, catalog = _registry()
    await registry.register("dw_ch", "Warehouse")
    await catalog.add_run(IngestRun(run_id="r1", source_id="dw_ch", started_at=NOW))
    assert (await registry.get("dw_ch")).last_run is not None


async def test_only_configured_sources_can_be_registered() -> None:
    registry, catalog = _registry()
    with pytest.raises(SourceNotConfiguredError, match=r"SOURCE_IDS.*SOURCE__OPS_PG__ADAPTER"):
        await registry.register("ops_pg", "Core")
    assert await catalog.get_source("ops_pg") is None


@pytest.mark.parametrize(("name", "description"), [("", ""), ("x" * 121, ""), ("ok", "y" * 2001)])
async def test_registration_is_validated(name: str, description: str) -> None:
    registry, _ = _registry()
    with pytest.raises(ValidationError):
        await registry.register("dw_ch", name, description)


async def test_a_registered_source_removed_from_settings_stays_visible() -> None:
    registry, catalog = _registry()
    await registry.register("dw_ch", "Warehouse")

    def factory(source_id: str, settings: SourceSettings) -> SourceAdapter:
        return _Leaky("ok")  # type: ignore[return-value]

    narrowed = SourceRegistry({}, catalog, factory, FakeClock(NOW), connect_timeout_s=1)
    (view,) = await narrowed.list()
    assert (view.source_id, view.configured, view.registered, view.adapter) == (
        "dw_ch",
        False,
        True,
        "clickhouse",
    )
    assert (view.host, view.user, view.database, view.secure) == (None, None, (), None)


async def test_unknown_source() -> None:
    registry, _ = _registry()
    with pytest.raises(SourceNotConfiguredError):
        await registry.get("nope")
    with pytest.raises(SourceNotConfiguredError):
        await registry.test_connection("nope")


async def test_connection_ok() -> None:
    registry, _ = _registry("ok")
    result = await registry.test_connection("dw_ch")
    assert (result.ok, result.detail, result.checked_at) == (
        True,
        "ClickHouse 25.8, 20 tables",
        NOW,
    )


@pytest.mark.parametrize(
    ("behaviour", "expected"),
    [
        (
            "raise",
            "ConnectionError: could not connect to harness_ro:***@ch.internal:8123: "
            "password *** rejected",
        ),
        ("bad", "auth failed for harness_ro:***@ch.internal:8123"),
        ("construct", "ValueError: bad connection harness_ro:***@ch.internal:8123"),
        ("hang", "no answer within 0.05s"),
    ],
)
async def test_failed_connections_never_echo_secrets(behaviour: str, expected: str) -> None:
    registry, _ = _registry(behaviour)
    result = await registry.test_connection("dw_ch")
    assert not result.ok
    assert result.detail == expected
    assert PASSWORD not in result.model_dump_json()


async def test_the_memory_adapter_connects() -> None:
    catalog = InMemoryCatalogStore()
    registry = SourceRegistry(
        {"dev": source_settings()},
        catalog,
        lambda source_id, _: InMemorySourceAdapter(source_id, [], clock=FakeClock(NOW)),
        FakeClock(NOW),
        connect_timeout_s=1,
    )
    assert (await registry.test_connection("dev")).ok


class _Closable(_Leaky):
    def __init__(self) -> None:
        super().__init__("ok")
        self.closed = False

    async def close(self) -> None:
        self.closed = True


async def test_connection_tests_release_the_adapter() -> None:
    adapter = _Closable()

    def factory(source_id: str, settings: SourceSettings) -> SourceAdapter:
        return adapter  # type: ignore[return-value]

    registry = SourceRegistry(
        SOURCES, InMemoryCatalogStore(), factory, FakeClock(NOW), connect_timeout_s=1
    )
    assert (await registry.test_connection("dw_ch")).ok
    assert adapter.closed  # its HTTP session doesn't outlive the request
