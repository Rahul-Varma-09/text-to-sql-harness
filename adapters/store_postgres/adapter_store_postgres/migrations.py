"""Schema migrations: numbered SQL files, applied and rolled back in transactions.

Files live in ``migrations/`` as ``NNNN_name.up.sql`` and ``NNNN_name.down.sql``, numbered from
0001 with no gaps; every migration has both directions. ``schema_migrations`` records each
applied version with a checksum of its ``up`` SQL, so a migration edited after it was applied
is reported instead of silently diverging. Each step runs in its own transaction (Postgres
DDL is transactional) under an advisory lock, so two migrators can't interleave.

The planning is pure (``discover``, ``plan``) and unit-tested; ``Migrator`` runs it.
"""

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import psycopg
from psycopg.rows import dict_row

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
FILE_PATTERN = re.compile(r"^(\d{4})_([a-z0-9_]+)\.(up|down)\.sql$")
ADVISORY_LOCK_KEY = 0x7453_4D49  # "t2s" migrations; any constant shared by all migrators

CREATE_LEDGER = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    integer     PRIMARY KEY,
    name       text        NOT NULL,
    checksum   text        NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


class MigrationError(RuntimeError):
    """The migration files or the applied history are inconsistent; nothing was changed."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: str
    down: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.up.encode("utf-8")).hexdigest()

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"


@dataclass(frozen=True)
class Applied:
    version: int
    name: str
    checksum: str
    applied_at: datetime


def discover(directory: Path = MIGRATIONS_DIR) -> tuple[Migration, ...]:
    """Read and validate the migration files."""
    parts: dict[int, dict[str, str]] = {}
    names: dict[int, str] = {}
    for path in sorted(directory.glob("*.sql")):
        match = FILE_PATTERN.match(path.name)
        if not match:
            raise MigrationError(f"{path.name}: expected NNNN_name.up.sql or NNNN_name.down.sql")
        version, name, direction = int(match.group(1)), match.group(2), match.group(3)
        if names.setdefault(version, name) != name:
            raise MigrationError(f"version {version:04d} has two names: {names[version]}, {name}")
        parts.setdefault(version, {})[direction] = path.read_text(encoding="utf-8")
    migrations = []
    for expected, version in enumerate(sorted(parts), start=1):
        if version != expected:
            raise MigrationError(f"migration {expected:04d} is missing (found {version:04d})")
        sql = parts[version]
        if missing := {"up", "down"} - set(sql):
            raise MigrationError(
                f"migration {version:04d} has no {', '.join(sorted(missing))} file"
            )
        migrations.append(Migration(version, names[version], sql["up"], sql["down"]))
    return tuple(migrations)


def plan(
    available: Sequence[Migration],
    applied: Sequence[Applied],
    direction: Literal["up", "down"],
    target: int | None = None,
) -> list[Migration]:
    """The migrations to run, in order. Validates the applied history against the files:
    applied versions must be 1..n with unchanged checksums."""
    by_version = {m.version: m for m in available}
    for expected, record in enumerate(sorted(applied, key=lambda a: a.version), start=1):
        if record.version != expected:
            raise MigrationError(f"applied history has a gap before {record.version:04d}")
        migration = by_version.get(record.version)
        if migration is None:
            raise MigrationError(
                f"applied migration {record.version:04d}_{record.name} is not in the code; "
                "is this an older checkout than the database?"
            )
        if migration.checksum != record.checksum:
            raise MigrationError(
                f"migration {migration.label} was changed after it was applied; "
                "add a new migration instead of editing an applied one"
            )
    current = len(applied)
    latest = len(available)
    if direction == "up":
        goal = latest if target is None else target
        if not current <= goal <= latest:
            raise MigrationError(f"cannot migrate up to {goal} from {current} (latest {latest})")
        return [by_version[v] for v in range(current + 1, goal + 1)]
    if target is None or not 0 <= target <= current:
        raise MigrationError(f"rolling back needs a target between 0 and {current}")
    return [by_version[v] for v in range(current, target, -1)]


class Migrator:
    def __init__(self, dsn: str, directory: Path = MIGRATIONS_DIR) -> None:
        self._dsn = dsn
        self._directory = directory

    async def _connect(self) -> psycopg.AsyncConnection[dict[str, object]]:
        return await psycopg.AsyncConnection.connect(self._dsn, row_factory=dict_row)

    @staticmethod
    async def _applied(conn: psycopg.AsyncConnection[dict[str, object]]) -> list[Applied]:
        await conn.execute(CREATE_LEDGER)
        rows = await (
            await conn.execute(
                "SELECT version, name, checksum, applied_at FROM schema_migrations ORDER BY version"
            )
        ).fetchall()
        return [Applied(**row) for row in rows]  # type: ignore[arg-type]

    async def status(self) -> list[tuple[Migration, Applied | None]]:
        available = discover(self._directory)
        async with await self._connect() as conn:
            applied = await self._applied(conn)
            await conn.commit()
        plan(available, applied, "up")  # validates history
        done = {a.version: a for a in applied}
        return [(m, done.get(m.version)) for m in available]

    async def pending(self) -> list[Migration]:
        return [m for m, applied in await self.status() if applied is None]

    async def up(self, target: int | None = None) -> list[Migration]:
        return await self._run("up", target)

    async def down(self, target: int) -> list[Migration]:
        return await self._run("down", target)

    async def _run(self, direction: Literal["up", "down"], target: int | None) -> list[Migration]:
        available = discover(self._directory)
        ran: list[Migration] = []
        async with await self._connect() as conn:
            await conn.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_KEY,))
            try:
                applied = await self._applied(conn)
                await conn.commit()
                for migration in plan(available, applied, direction, target):
                    async with conn.transaction():
                        if direction == "up":
                            await conn.execute(migration.up.encode("utf-8"))
                            await conn.execute(
                                "INSERT INTO schema_migrations (version, name, checksum) "
                                "VALUES (%s, %s, %s)",
                                (migration.version, migration.name, migration.checksum),
                            )
                        else:
                            await conn.execute(migration.down.encode("utf-8"))
                            await conn.execute(
                                "DELETE FROM schema_migrations WHERE version = %s",
                                (migration.version,),
                            )
                    ran.append(migration)
            finally:
                await conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
                await conn.commit()
        return ran
