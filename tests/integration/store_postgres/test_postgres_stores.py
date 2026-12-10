"""T3: migrations apply, roll back and re-apply on real Postgres; both stores pass their
port contracts there; users survive an app restart. Needs `make infra-up`."""

import asyncio
import shutil
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from adapter_store_postgres import (
    MIGRATIONS_DIR,
    MigrationError,
    Migrator,
    PostgresStores,
    SchemaNotReadyError,
    discover,
)
from app.configuration import settings_with_saved
from app.container import build_container
from app.factory import create_app
from harness.config import Settings, load_settings
from harness.core import (
    AuditLog,
    CatalogStore,
    EventNotifier,
    EventStore,
    FindingStore,
    ForecastStore,
    Principal,
    PrincipalKind,
    Role,
    SkillStore,
    UserStore,
)
from testkit.contracts import (
    AuditLogContract,
    CatalogStoreContract,
    EventNotifierContract,
    EventStoreContract,
    FindingStoreContract,
    ForecastStoreContract,
    SessionMemoryContract,
    SkillStoreContract,
    UserStoreContract,
)
from testkit.contracts.audit import entry as audit_entry
from testkit.contracts.events import draft as event_draft
from testkit.seed import load_infra_env

pytestmark = pytest.mark.postgres

INFRA = load_infra_env()
REPO_ROOT = Path(__file__).resolve().parents[3]
APP_TABLES = (
    "artifact_evidence, artifact_revisions, artifacts, column_profiles, catalog_columns, "
    "catalog_objects, ingest_runs, catalog_sources, refresh_sessions, db_role_mappings, users, "
    "audit_log, findings, forecasts, skill_versions"
)

SHIPPED = [m.label for m in discover(MIGRATIONS_DIR)]
"""Every migration in the code, in order."""


def _dsn(database: str) -> str:
    return (
        f"postgresql://{INFRA.pg_admin_user}:{INFRA.pg_admin_password}"
        f"@{INFRA.host}:{INFRA.pg_port}/{database}"
    )


def _admin() -> psycopg.Connection:
    return psycopg.connect(_dsn("postgres"), autocommit=True)


@pytest.fixture
def database() -> Iterator[str]:
    """A brand-new, empty database, dropped afterwards."""
    name = f"t2s_it_{uuid4().hex[:10]}"
    with _admin() as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        yield _dsn(name)
    finally:
        with _admin() as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def _tables(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    return {r[0] for r in rows}


# ------------------------------------------------------------------ migrations


async def test_migrations_apply_roll_back_and_reapply(database: str) -> None:
    migrator = Migrator(database)
    labels = SHIPPED
    assert labels[:4] == ["0001_auth", "0002_catalog", "0003_audit", "0004_object_details"]
    assert [m.label for m in await migrator.pending()] == labels

    applied = await migrator.up()
    assert [m.label for m in applied] == labels
    assert {"users", "refresh_sessions", "catalog_objects", "artifact_evidence", "audit_log"} <= (
        _tables(database)
    )
    assert await migrator.pending() == []
    assert await migrator.up() == []  # idempotent

    rolled = await migrator.down(0)
    assert [m.label for m in rolled] == labels[::-1]
    assert _tables(database) == {"schema_migrations"}

    assert len(await migrator.up()) == len(labels)
    assert all(applied is not None for _, applied in await migrator.status())


async def test_partial_migration_and_one_step_back(database: str) -> None:
    migrator = Migrator(database)
    await migrator.up(target=1)
    assert "users" in _tables(database)
    assert "catalog_objects" not in _tables(database)
    assert [m.label for m in await migrator.pending()] == SHIPPED[1:]
    await migrator.up()
    await migrator.down(1)
    assert "catalog_objects" not in _tables(database)
    assert "users" in _tables(database)


async def test_an_edited_applied_migration_is_refused(database: str, tmp_path: Path) -> None:
    await Migrator(database).up()
    edited = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, edited)
    first = edited / "0001_auth.up.sql"
    first.write_text(first.read_text() + "\n-- edited\n", encoding="utf-8")
    with pytest.raises(MigrationError, match="0001_auth was changed after it was applied"):
        await Migrator(database, edited).up()


async def test_concurrent_migrators_apply_each_migration_once(database: str) -> None:
    results = await asyncio.gather(Migrator(database).up(), Migrator(database).up())
    assert sorted(len(r) for r in results) == [0, len(SHIPPED)]


async def test_stores_refuse_to_open_on_an_unmigrated_schema(database: str) -> None:
    await Migrator(database).up(target=1)
    with pytest.raises(SchemaNotReadyError, match=r"0002_catalog.*make db-migrate"):
        await PostgresStores(database, 2).open()


async def test_ping_names_the_server(database: str) -> None:
    await Migrator(database).up()
    stores = PostgresStores(database, 2)
    await stores.open()
    try:
        assert (await stores.ping()).startswith("PostgreSQL ")
    finally:
        await stores.close()


# ------------------------------------------------------------------ store contracts


@pytest.fixture(scope="module")
def migrated() -> Iterator[str]:
    """One migrated database for the contract suites; tables are emptied between tests."""
    name = f"t2s_it_{uuid4().hex[:10]}"
    with _admin() as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    asyncio.run(Migrator(_dsn(name)).up())
    try:
        yield _dsn(name)
    finally:
        with _admin() as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
async def stores(migrated: str) -> AsyncIterator[PostgresStores]:
    with psycopg.connect(migrated, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {APP_TABLES} CASCADE")
    bundle = PostgresStores(migrated, 4)
    await bundle.open()
    try:
        yield bundle
    finally:
        await bundle.close()


class TestPostgresUserStore(UserStoreContract):
    @pytest.fixture
    def store(self, stores: PostgresStores) -> UserStore:
        return stores.users


class TestPostgresCatalogStore(CatalogStoreContract):
    @pytest.fixture
    def store(self, stores: PostgresStores) -> CatalogStore:
        return stores.catalog


class TestPostgresAuditLog(AuditLogContract):
    @pytest.fixture
    def log(self, stores: PostgresStores) -> AuditLog:
        return stores.audit


async def test_the_audit_log_is_append_only(stores: PostgresStores, migrated: str) -> None:
    await stores.audit.record(audit_entry("a1"))
    with psycopg.connect(migrated, autocommit=True) as conn:
        for statement in ("UPDATE audit_log SET note = 'x'", "DELETE FROM audit_log"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute(statement)
    assert [e.entry_id for e in await stores.audit.entries()] == ["a1"]


class TestPostgresEventStore(EventStoreContract):
    @pytest.fixture
    def store(self, stores: PostgresStores) -> EventStore:
        return stores.events


class TestPostgresFindingStore(FindingStoreContract):
    @pytest.fixture
    def store(self, stores: PostgresStores) -> FindingStore:
        return stores.findings


class TestPostgresForecastStore(ForecastStoreContract):
    @pytest.fixture
    def store(self, stores: PostgresStores) -> ForecastStore:
        return stores.forecasts


class TestPostgresSkillStore(SkillStoreContract):
    @pytest.fixture
    def store(self, stores: PostgresStores) -> SkillStore:
        return stores.skills


class TestPostgresEventNotifier(EventNotifierContract):
    """LISTEN/NOTIFY from the ``events`` trigger (migration 0006), across connections."""

    @pytest.fixture
    def notifier(self, stores: PostgresStores) -> EventNotifier:
        return stores.notifier

    @pytest.fixture
    def store(self, stores: PostgresStores) -> EventStore:
        return stores.events


class TestSessionMemoryOnPostgres(SessionMemoryContract):
    @pytest.fixture
    def events(self, stores: PostgresStores) -> EventStore:
        return stores.events


async def test_the_event_log_is_append_only(stores: PostgresStores, migrated: str) -> None:
    await stores.events.append("s-1", [event_draft()])
    with psycopg.connect(migrated, autocommit=True) as conn:
        for statement in ("UPDATE events SET type = 'x.y'", "DELETE FROM events"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute(statement)
    assert len(await stores.events.read("s-1")) == 1


async def test_concurrent_appends_to_one_stream_stay_gap_free(stores: PostgresStores) -> None:
    stream = f"race-{uuid4()}"
    await asyncio.gather(*(stores.events.append(stream, [event_draft(n=i)]) for i in range(20)))
    assert [e.seq for e in await stores.events.read(stream)] == list(range(20))


# ------------------------------------------------------------------ the app on Postgres


def _app_settings(dsn: str) -> Settings:
    settings = load_settings(REPO_ROOT / ".env.integration", environ={})
    return settings.model_copy(
        update={
            # the throwaway database on the stack's server, named by the fixture's DSN
            "stores": settings.stores.model_copy(
                update={"meta_db_database": urlsplit(dsn).path.lstrip("/")}
            ),
            "auth": settings.auth.model_copy(
                update={
                    "bootstrap_admin_email": "root@example.in",
                    "bootstrap_admin_password": SecretStr("bootstrap password"),
                }
            ),
        }
    )


def test_users_survive_an_app_restart(database: str) -> None:
    asyncio.run(Migrator(database).up())
    settings = _app_settings(database)
    login = {"email": "root@example.in", "password": "bootstrap password"}

    with TestClient(create_app(container=build_container(settings))) as first:
        token = first.post("/api/v1/auth/login", json=login).json()["access_token"]
        first.post(
            "/api/v1/auth/password",
            headers={"Authorization": f"Bearer {token}"},
            json={"current_password": "bootstrap password", "new_password": "a lasting password"},
        ).raise_for_status()

    # a new process: the bootstrap admin is not recreated, the changed password still works
    with TestClient(create_app(container=build_container(settings))) as second:
        assert second.post("/api/v1/auth/login", json=login).status_code == 401
        relogin = second.post(
            "/api/v1/auth/login",
            json={"email": "root@example.in", "password": "a lasting password"},
        )
        assert relogin.status_code == 200
        me = second.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {relogin.json()['access_token']}"}
        ).json()
        assert (me["roles"], me["must_change_password"]) == (["admin"], False)


def test_saved_settings_apply_when_the_app_starts_again(database: str) -> None:
    """A value saved on the Configuration page is in the API after a restart."""
    asyncio.run(Migrator(database).up())
    settings = _app_settings(database)
    admin = Principal(
        subject_id="u-ada",
        kind=PrincipalKind.USER,
        display_name="Ada",
        roles=frozenset({Role.ADMIN}),
    )

    async def save() -> None:
        container = build_container(settings)
        await container.stores.open()
        try:
            await container.configuration.set("UI_PAGE_SIZE", "50", admin, note="longer lists")
        finally:
            await container.stores.close()

    asyncio.run(save())
    restarted = settings_with_saved(settings)
    assert restarted.ui.page_size == 50
    assert restarted.query == settings.query
