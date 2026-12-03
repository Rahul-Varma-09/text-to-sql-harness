"""In-memory SourceAdapter backed by stdlib SQLite, so compiled SQL really executes.

Tables are created from ``FakeTable`` definitions, then the connection is switched to
read-only (``PRAGMA query_only``), mirroring the read-only role real sources run under.
Each namespace other than ``main`` is an attached in-memory database, so qualified names
such as ``silver.sz_trip`` resolve in SQL as they would on a multi-database source.
"""

import sqlite3
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from harness.core._base import Scalar
from harness.core.errors import (
    AccessDeniedError,
    QueryFailedError,
    QueryLimitExceededError,
    SourceUnavailableError,
)
from harness.core.ports.clock import Clock
from harness.core.ports.source import (
    ColumnInfo,
    ColumnProfile,
    CompiledQuery,
    ConnectionCheck,
    ExplainResult,
    ForeignKey,
    ObjectKind,
    ObjectRef,
    QueryLogEntry,
    QueryResult,
    ResultColumn,
    SourceObject,
    ValueOverlap,
)
from harness.core.principal import Principal

NAMESPACE = "main"
Row = tuple[Scalar | None, ...]


@dataclass(frozen=True)
class FakeTable:
    name: str
    columns: tuple[tuple[str, str], ...]
    """(column name, declared type) pairs; SQLite accepts engine-like names."""
    rows: tuple[Row, ...] = ()
    primary_key: tuple[str, ...] = ()
    nullable: frozenset[str] = field(default_factory=frozenset)
    foreign_keys: tuple[tuple[tuple[str, ...], str, tuple[str, ...]], ...] = ()
    """(columns, referenced table, referenced columns): declared keys to report. The
    referenced table is ``name`` (same namespace) or ``namespace.name``."""
    namespace: str = NAMESPACE
    engine: str = ""
    """Reported as ``SourceObject.engine`` (e.g. the seed's ``ReplacingMergeTree(...)``)."""

    @property
    def ref(self) -> ObjectRef:
        return ObjectRef(namespace=self.namespace, name=self.name)

    def references(self, table: str) -> ObjectRef:
        namespace, _, name = table.rpartition(".")
        return ObjectRef(namespace=namespace or self.namespace, name=name)


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _qualified(ref: ObjectRef) -> str:
    return f"{_quote(ref.namespace)}.{_quote(ref.name)}"


def _sqlite_type(value: object) -> str:
    match value:
        case bool() | int():
            return "INTEGER"
        case float():
            return "REAL"
        case str():
            return "TEXT"
        case _:
            return "NULL"


class InMemorySourceAdapter:
    def __init__(
        self,
        source_id: str,
        tables: Sequence[FakeTable],
        *,
        clock: Clock,
        query_log: Sequence[QueryLogEntry] = (),
        engine: str = "memory",
        top_values: int = 10,
        available: bool = True,
    ) -> None:
        self._source_id = source_id
        self._engine = engine
        self._clock = clock
        self._top_values = top_values
        self._tables = {(t.namespace, t.name): t for t in tables}
        self._log = list(query_log)
        self.available = available
        self.executed_roles: list[str] = []
        """The db_role each execute ran under, in order."""
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        for namespace in sorted({t.namespace for t in tables} - {NAMESPACE}):
            self._conn.execute(f"ATTACH DATABASE ':memory:' AS {_quote(namespace)}")
        for table in tables:
            columns = ", ".join(f"{_quote(n)} {t}" for n, t in table.columns)
            self._conn.execute(f"CREATE TABLE {_qualified(table.ref)} ({columns})")
            if table.rows:
                marks = ", ".join("?" for _ in table.columns)
                self._conn.executemany(
                    f"INSERT INTO {_qualified(table.ref)} VALUES ({marks})",  # noqa: S608 - quoted
                    table.rows,
                )
        self._conn.commit()
        self._conn.execute("PRAGMA query_only = ON")

    @property
    def source_id(self) -> str:
        return self._source_id

    @property
    def engine(self) -> str:
        return self._engine

    def _require_available(self) -> None:
        if not self.available:
            raise SourceUnavailableError(f"source {self._source_id!r} is unavailable")

    @staticmethod
    def _require_role(principal: Principal) -> str:
        if principal.db_role is None:
            raise AccessDeniedError(f"principal {principal.subject_id!r} has no database role")
        return principal.db_role

    async def test_connection(self) -> ConnectionCheck:
        if not self.available:
            return ConnectionCheck(ok=False, detail="source unavailable")
        return ConnectionCheck(ok=True, detail=f"{len(self._tables)} tables")

    async def introspect(self) -> Sequence[SourceObject]:
        self._require_available()
        return tuple(
            SourceObject(
                ref=t.ref,
                kind=ObjectKind.TABLE,
                columns=tuple(
                    ColumnInfo(name=n, native_type=typ, nullable=n in t.nullable)
                    for n, typ in t.columns
                ),
                primary_key=t.primary_key,
                engine=t.engine,
                foreign_keys=tuple(
                    ForeignKey(
                        columns=cols,
                        references=t.references(table),
                        referenced_columns=ref_cols,
                    )
                    for cols, table, ref_cols in t.foreign_keys
                ),
                estimated_rows=len(t.rows),
            )
            for t in self._tables.values()
        )

    async def profile(self, ref: ObjectRef, sample_rows: int) -> Sequence[ColumnProfile]:
        self._require_available()
        table = self._tables.get((ref.namespace, ref.name))
        if table is None:
            raise QueryFailedError(f"unknown object {ref.namespace}.{ref.name}")
        rows = table.rows[:sample_rows]
        profiles = []
        for index, (name, _) in enumerate(table.columns):
            values = [row[index] for row in rows]
            present = [v for v in values if v is not None]
            counts = Counter(present).most_common(self._top_values)
            profiles.append(
                ColumnProfile(
                    column=name,
                    null_fraction=(len(values) - len(present)) / len(values) if values else 0.0,
                    distinct_estimate=len(set(present)),
                    min_value=min(present) if present else None,
                    max_value=max(present) if present else None,
                    top_values=tuple(counts),
                    sampled_rows=len(rows),
                )
            )
        return tuple(profiles)

    async def read_query_log(self, since: datetime, limit: int) -> Sequence[QueryLogEntry]:
        self._require_available()
        entries = sorted(
            (e for e in self._log if e.executed_at >= since), key=lambda e: e.executed_at
        )
        return tuple(entries[:limit])

    def _column(self, ref: ObjectRef, column: str) -> str:
        table = self._tables.get((ref.namespace, ref.name))
        if table is None:
            raise QueryFailedError(f"unknown object {ref.namespace}.{ref.name}")
        if column not in {name for name, _ in table.columns}:
            raise QueryFailedError(f"unknown column {ref.name}.{column}")
        return f"{_qualified(ref)}.{_quote(column)}"

    async def value_overlap(
        self,
        child: ObjectRef,
        child_column: str,
        parent: ObjectRef,
        parent_column: str,
        sample_rows: int,
    ) -> ValueOverlap:
        self._require_available()
        self._column(child, child_column)
        self._column(parent, parent_column)
        c, p = _quote(child_column), _quote(parent_column)
        row = self._conn.execute(
            f"SELECT COUNT(DISTINCT v), "  # noqa: S608 - names checked against the schema and quoted
            f"COUNT(DISTINCT CASE WHEN v IN (SELECT {p} FROM {_qualified(parent)}) THEN v END), "
            f"COUNT(*) FROM (SELECT {c} AS v FROM {_qualified(child)} "
            f"WHERE {c} IS NOT NULL LIMIT ?)",
            (sample_rows,),
        ).fetchone()
        return ValueOverlap(child_distinct=row[0], matched=row[1], sampled_rows=row[2])

    async def explain(self, query: CompiledQuery, principal: Principal) -> ExplainResult:
        self._require_available()
        self._require_role(principal)
        try:
            plan = self._conn.execute(
                f"EXPLAIN QUERY PLAN {query.statement}", query.parameters
            ).fetchall()
        except sqlite3.Error as exc:
            raise QueryFailedError(str(exc)) from exc
        return ExplainResult(
            estimated_rows_scanned=None, plan="\n".join(str(row[-1]) for row in plan)
        )

    async def execute(
        self, query: CompiledQuery, principal: Principal, max_rows: int, timeout_s: float
    ) -> QueryResult:
        self._require_available()
        role = self._require_role(principal)
        self.executed_roles.append(role)
        started = time.monotonic()
        deadline = started + timeout_s
        self._conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        try:
            cursor = self._conn.execute(query.statement, query.parameters)
            fetched = cursor.fetchmany(max_rows + 1)
        except sqlite3.OperationalError as exc:
            message = str(exc)
            if "interrupted" in message:
                raise QueryLimitExceededError(f"query exceeded {timeout_s}s") from exc
            if "readonly" in message or "read-only" in message:
                raise AccessDeniedError(f"role {role!r} is read-only") from exc
            raise QueryFailedError(message) from exc
        except sqlite3.Error as exc:
            raise QueryFailedError(str(exc)) from exc
        finally:
            self._conn.set_progress_handler(None, 0)
        rows: tuple[Row, ...] = tuple(tuple(r) for r in fetched[:max_rows])
        names = [d[0] for d in cursor.description or ()]
        columns = tuple(
            ResultColumn(
                name=name,
                native_type=next((_sqlite_type(r[i]) for r in rows if r[i] is not None), "NULL"),
            )
            for i, name in enumerate(names)
        )
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self._log.append(
            QueryLogEntry(
                statement=query.statement,
                executed_at=self._clock.now(),
                duration_ms=elapsed_ms,
                rows_read=len(rows),
                user=role,
            )
        )
        return QueryResult(
            columns=columns,
            rows=rows,
            truncated=len(fetched) > max_rows,
            elapsed_ms=elapsed_ms,
        )
