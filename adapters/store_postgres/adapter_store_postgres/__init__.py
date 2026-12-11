"""Postgres stores (users and the knowledge catalog) with SQL migrations.

Selected with ``META_DB_ADAPTER=postgres``: the app finds ``postgres_stores`` through the
``t2s.stores`` entry point. Opening checks the schema is fully migrated and refuses to start
otherwise (``make db-migrate``).
"""

from psycopg_pool import AsyncConnectionPool

from adapter_store_postgres.audit import PostgresAuditLog
from adapter_store_postgres.catalog import PostgresCatalogStore
from adapter_store_postgres.connection import conninfo
from adapter_store_postgres.events import PostgresEventStore
from adapter_store_postgres.findings import PostgresFindingStore
from adapter_store_postgres.forecasts import PostgresForecastStore
from adapter_store_postgres.migrations import (
    MIGRATIONS_DIR,
    Applied,
    Migration,
    MigrationError,
    Migrator,
    discover,
    plan,
)
from adapter_store_postgres.notifications import PostgresEventNotifier
from adapter_store_postgres.skills import PostgresSkillStore
from adapter_store_postgres.users import PostgresUserStore
from harness.config import Settings
from harness.core import (
    AuditLog,
    CatalogStore,
    EventNotifier,
    EventStore,
    FindingStore,
    ForecastStore,
    SkillStore,
    UserStore,
)


class SchemaNotReadyError(RuntimeError):
    """The database has migrations pending; run them before starting the app."""


class PostgresStores:
    def __init__(self, dsn: str, max_size: int) -> None:
        self._dsn = dsn
        self._pool = AsyncConnectionPool(
            dsn,
            min_size=1,
            max_size=max_size,
            open=False,
            kwargs={"autocommit": True},
        )
        self._users = PostgresUserStore(self._pool)
        self._catalog = PostgresCatalogStore(self._pool)
        self._audit = PostgresAuditLog(self._pool)
        self._events = PostgresEventStore(self._pool)
        self._notifier = PostgresEventNotifier(dsn)
        self._findings = PostgresFindingStore(self._pool)
        self._forecasts = PostgresForecastStore(self._pool)
        self._skills = PostgresSkillStore(self._pool)

    @property
    def users(self) -> UserStore:
        return self._users

    @property
    def catalog(self) -> CatalogStore:
        return self._catalog

    @property
    def audit(self) -> AuditLog:
        return self._audit

    @property
    def events(self) -> EventStore:
        return self._events

    @property
    def findings(self) -> FindingStore:
        return self._findings

    @property
    def forecasts(self) -> ForecastStore:
        return self._forecasts

    @property
    def skills(self) -> SkillStore:
        return self._skills

    @property
    def notifier(self) -> EventNotifier:
        return self._notifier

    async def open(self) -> None:
        pending = await Migrator(self._dsn).pending()
        if pending:
            labels = ", ".join(m.label for m in pending)
            raise SchemaNotReadyError(
                f"{len(pending)} migration(s) pending ({labels}); run `make db-migrate`, or in "
                "production the scripts in docs/deployment/sql/postgres_upgrades"
            )
        await self._pool.open(wait=True)

    async def close(self) -> None:
        await self._pool.close()

    async def ping(self) -> str:
        async with self._pool.connection() as conn:
            cursor = await conn.execute("SELECT current_setting('server_version')")
            row = await cursor.fetchone()
        return f"PostgreSQL {row[0] if row else 'unknown version'}"


def postgres_stores(settings: Settings) -> PostgresStores:
    """Entry point for ``META_DB_ADAPTER=postgres``."""
    return PostgresStores(conninfo(settings.stores.meta_db), settings.stores.meta_db_pool_max)


__all__ = [
    "MIGRATIONS_DIR",
    "Applied",
    "Migration",
    "MigrationError",
    "Migrator",
    "PostgresAuditLog",
    "PostgresCatalogStore",
    "PostgresEventNotifier",
    "PostgresFindingStore",
    "PostgresStores",
    "PostgresUserStore",
    "SchemaNotReadyError",
    "conninfo",
    "discover",
    "plan",
    "postgres_stores",
]
