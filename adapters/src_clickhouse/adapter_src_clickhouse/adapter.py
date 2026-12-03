"""SourceAdapter for ClickHouse over HTTP (clickhouse-connect's async client).

- introspect: ``system.tables`` and ``system.columns`` of the DSN's databases, with sort,
  primary and partition keys as ClickHouse reports them (expressions kept as written);
- profile: one pass over a ``LIMIT`` sample using sketches: ``uniq`` for distinct counts and
  ``approx_top_count`` for frequent values; min and max only for comparable scalar types;
- read_query_log: finished SELECTs that touch or name the databases, from ``system.query_log``;
- explain: ``EXPLAIN ESTIMATE`` for rows to scan, plus the ``EXPLAIN`` plan text;
- execute: row cap and time limit as per-query settings, so the server stops the work
  (the source's user must allow setting changes while read-only: ``readonly = 2``).

Queries run as the DSN's user. A principal may use the source only with the database role
the source is configured for (``SOURCE__<ID>__ROLE``); per-principal ClickHouse roles come
with the executor in P3.7.
"""

import asyncio
import math
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol, cast

import clickhouse_connect
from clickhouse_connect.driver.exceptions import DatabaseError, OperationalError

from adapter_src_clickhouse.parsing import (
    Connection,
    is_comparable,
    is_nullable,
    object_kind,
    split_expressions,
    to_scalar,
    translate,
)
from harness.core import (
    AccessDeniedError,
    Clock,
    ColumnInfo,
    ColumnProfile,
    CompiledQuery,
    ConnectionCheck,
    ExplainResult,
    HarnessError,
    ObjectRef,
    Principal,
    QueryFailedError,
    QueryLogEntry,
    QueryResult,
    ResultColumn,
    SourceObject,
    SourceUnavailableError,
    ValueOverlap,
)

ENGINE = "clickhouse"


class QueryResultLike(Protocol):
    @property
    def result_rows(self) -> Sequence[Sequence[Any]]: ...

    @property
    def column_names(self) -> Sequence[str]: ...

    @property
    def column_types(self) -> Sequence[Any]: ...


class ClickHouseClient(Protocol):
    """The slice of clickhouse-connect's AsyncClient the adapter uses."""

    async def query(
        self,
        query: str,
        parameters: Mapping[str, Any] | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> QueryResultLike: ...

    async def close(self) -> None: ...


def quote_identifier(name: str) -> str:
    return "`" + name.replace("\\", "\\\\").replace("`", "\\`") + "`"


class ClickHouseSourceAdapter:
    def __init__(
        self,
        source_id: str,
        connection: Connection,
        *,
        db_role: str | None,
        clock: Clock,
        profile_top_k: int,
        connect_timeout_s: float,
        client: ClickHouseClient | None = None,
    ) -> None:
        self._source_id = source_id
        self._conn = connection
        self._db_role = db_role
        self._clock = clock
        self._top_k = profile_top_k
        self._connect_timeout = connect_timeout_s
        self._client = client
        self._lock = asyncio.Lock()

    @property
    def source_id(self) -> str:
        return self._source_id

    @property
    def engine(self) -> str:
        return ENGINE

    @property
    def database(self) -> str:
        """The default database (the DSN's first)."""
        return self._conn.database

    @property
    def databases(self) -> tuple[str, ...]:
        return self._conn.databases

    # ---------------------------------------------------------------- plumbing

    async def _get_client(self) -> ClickHouseClient:
        async with self._lock:
            if self._client is None:
                try:
                    client = await clickhouse_connect.get_async_client(
                        host=self._conn.host,
                        port=self._conn.port or (8443 if self._conn.secure else 8123),
                        username=self._conn.username,
                        password=self._conn.password,
                        database=self._conn.database,
                        secure=self._conn.secure,
                        connect_timeout=self._connect_timeout,
                    )
                except (OperationalError, OSError, TimeoutError) as exc:
                    raise translate(exc, connection_error=True) from exc
                except DatabaseError as exc:
                    raise translate(exc, connection_error=False) from exc
                self._client = cast(ClickHouseClient, client)
            return self._client

    async def _query(
        self,
        sql: str,
        parameters: Mapping[str, Any] | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> QueryResultLike:
        client = await self._get_client()
        try:
            return await client.query(sql, parameters=parameters, settings=settings)
        except (OperationalError, OSError, TimeoutError) as exc:
            raise translate(exc, connection_error=True) from exc
        except DatabaseError as exc:
            raise translate(exc, connection_error=False) from exc

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    def _require_role(self, principal: Principal) -> str:
        role = principal.db_role
        if role is None:
            raise AccessDeniedError(f"principal {principal.subject_id!r} has no database role")
        if self._db_role is not None and role != self._db_role:
            raise AccessDeniedError(
                f"database role {role!r} cannot use source {self._source_id!r}, which runs as "
                f"{self._db_role!r}"
            )
        return role

    # ---------------------------------------------------------------- the port

    async def test_connection(self) -> ConnectionCheck:
        try:
            version = (await self._query("SELECT version()")).result_rows[0][0]
            tables = (
                await self._query(
                    "SELECT count() FROM system.tables WHERE database IN {dbs:Array(String)}",
                    {"dbs": list(self.databases)},
                )
            ).result_rows[0][0]
        except HarnessError as exc:
            return ConnectionCheck(ok=False, detail=str(exc))
        return ConnectionCheck(
            ok=True,
            detail=f"ClickHouse {version}, {tables} tables in {', '.join(self.databases)}",
        )

    async def introspect(self) -> Sequence[SourceObject]:
        tables = await self._query(
            "SELECT database, name, engine, comment, total_rows, sorting_key, primary_key, "
            "partition_key FROM system.tables "
            "WHERE database IN {dbs:Array(String)} AND NOT is_temporary ORDER BY database, name",
            {"dbs": list(self.databases)},
        )
        columns = await self._query(
            "SELECT database, table, name, type, comment FROM system.columns "
            "WHERE database IN {dbs:Array(String)} ORDER BY database, table, position",
            {"dbs": list(self.databases)},
        )
        by_table: dict[tuple[str, str], list[ColumnInfo]] = {}
        for database, table, name, native_type, comment in columns.result_rows:
            by_table.setdefault((database, table), []).append(
                ColumnInfo(
                    name=name,
                    native_type=native_type,
                    nullable=is_nullable(native_type),
                    comment=comment or "",
                )
            )
        found = []
        for row in tables.result_rows:
            database, name, engine, comment, total_rows, sorting, primary, partition = row
            if (database, name) not in by_table:
                continue  # no visible columns: not readable by this user
            found.append(
                SourceObject(
                    ref=ObjectRef(namespace=database, name=name),
                    kind=object_kind(engine),
                    columns=tuple(by_table[database, name]),
                    primary_key=split_expressions(primary or ""),
                    sort_key=split_expressions(sorting or ""),
                    partition_key=split_expressions(partition or ""),
                    estimated_rows=total_rows,
                    comment=comment or "",
                    engine=engine or "",
                )
            )
        return tuple(found)

    async def profile(self, ref: ObjectRef, sample_rows: int) -> Sequence[ColumnProfile]:
        columns = (
            await self._query(
                "SELECT name, type FROM system.columns "
                "WHERE database = {db:String} AND table = {table:String} ORDER BY position",
                {"db": ref.namespace, "table": ref.name},
            )
        ).result_rows
        if not columns:
            raise QueryFailedError(f"unknown object {ref.namespace}.{ref.name}")
        select = ["count()"]
        for name, native_type in columns:
            q = quote_identifier(name)
            select += [f"countIf(isNull({q}))", f"uniq({q})"]
            if is_comparable(native_type):
                select += [f"min({q})", f"max({q})", f"approx_top_count({self._top_k})({q})"]
            else:
                select += ["NULL", "NULL", "[]"]
        sample = (
            f"SELECT {', '.join(quote_identifier(n) for n, _ in columns)} "  # noqa: S608 - quoted
            f"FROM {quote_identifier(ref.namespace)}.{quote_identifier(ref.name)} "
            "LIMIT {sample:UInt64}"
        )
        row = (
            await self._query(
                f"SELECT {', '.join(select)} FROM ({sample})",  # noqa: S608 - identifiers quoted
                {"sample": sample_rows},
            )
        ).result_rows[0]
        sampled = int(row[0])
        profiles = []
        for i, (name, _) in enumerate(columns):
            nulls, distinct, low, high, top = row[1 + i * 5 : 6 + i * 5]
            profiles.append(
                ColumnProfile(
                    column=name,
                    null_fraction=(int(nulls) / sampled) if sampled else 0.0,
                    distinct_estimate=int(distinct),
                    min_value=to_scalar(low),
                    max_value=to_scalar(high),
                    top_values=tuple(
                        (value, int(entry["count"]))
                        for entry in top or ()
                        if (value := to_scalar(entry["item"])) is not None
                    ),
                    sampled_rows=sampled,
                )
            )
        return tuple(profiles)

    async def read_query_log(self, since: datetime, limit: int) -> Sequence[QueryLogEntry]:
        rows = (
            await self._query(
                "SELECT query, event_time_microseconds, query_duration_ms, read_rows, user "
                "FROM system.query_log WHERE type = 'QueryFinish' AND query_kind = 'Select' "
                # metadata-only answers (a bare count()) log no databases, so also match
                # queries that name the database
                "AND (hasAny(databases, {dbs:Array(String)}) "
                "OR arrayExists(d -> positionCaseInsensitive(query, concat(d, '.')) > 0, "
                "{dbs:Array(String)})) "
                "AND event_time_microseconds >= toDateTime64({since:String}, 6, 'UTC') "
                "ORDER BY event_time_microseconds LIMIT {limit:UInt64}",
                {
                    "dbs": list(self.databases),
                    "since": since.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f"),
                    "limit": limit,
                },
            )
        ).result_rows
        entries = []
        for statement, at, duration, read_rows, user in rows:
            executed_at = at if at.tzinfo else at.replace(tzinfo=UTC)
            entries.append(
                QueryLogEntry(
                    statement=statement,
                    executed_at=executed_at,
                    duration_ms=int(duration),
                    rows_read=int(read_rows),
                    user=user or None,
                )
            )
        return tuple(entries)

    async def value_overlap(
        self,
        child: ObjectRef,
        child_column: str,
        parent: ObjectRef,
        parent_column: str,
        sample_rows: int,
    ) -> ValueOverlap:
        child_table = f"{quote_identifier(child.namespace)}.{quote_identifier(child.name)}"
        parent_table = f"{quote_identifier(parent.namespace)}.{quote_identifier(parent.name)}"
        c, p = quote_identifier(child_column), quote_identifier(parent_column)
        row = (
            await self._query(
                f"SELECT uniqExact(v), uniqExactIf(v, v IN (SELECT {p} FROM {parent_table})), "  # noqa: S608 - identifiers quoted
                f"count() FROM (SELECT {c} AS v FROM {child_table} WHERE {c} IS NOT NULL "
                "LIMIT {sample:UInt64})",
                {"sample": sample_rows},
            )
        ).result_rows[0]
        return ValueOverlap(
            child_distinct=int(row[0]), matched=int(row[1]), sampled_rows=int(row[2])
        )

    async def explain(self, query: CompiledQuery, principal: Principal) -> ExplainResult:
        self._require_role(principal)
        estimate = await self._query(f"EXPLAIN ESTIMATE {query.statement}", query.parameters)
        names = list(estimate.column_names)
        rows_at = names.index("rows") if "rows" in names else None
        scanned = (
            sum(int(r[rows_at]) for r in estimate.result_rows)
            if rows_at is not None and estimate.result_rows
            else None
        )
        plan = await self._query(f"EXPLAIN {query.statement}", query.parameters)
        return ExplainResult(
            estimated_rows_scanned=scanned,
            plan="\n".join(str(r[0]) for r in plan.result_rows),
        )

    async def execute(
        self, query: CompiledQuery, principal: Principal, max_rows: int, timeout_s: float
    ) -> QueryResult:
        self._require_role(principal)
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(
                self._query(
                    query.statement,
                    query.parameters,
                    settings={
                        "max_execution_time": max(1, math.ceil(timeout_s)),
                        "timeout_overflow_mode": "throw",
                        "max_result_rows": max_rows + 1,
                        "result_overflow_mode": "break",
                    },
                ),
                timeout=timeout_s + self._connect_timeout,
            )
        except TimeoutError as exc:
            raise SourceUnavailableError(f"no answer from ClickHouse within {timeout_s}s") from exc
        rows = [tuple(to_scalar(v) for v in row) for row in result.result_rows]
        return QueryResult(
            columns=tuple(
                ResultColumn(name=name, native_type=getattr(kind, "name", str(kind)))
                for name, kind in zip(result.column_names, result.column_types, strict=True)
            ),
            rows=tuple(rows[:max_rows]),
            truncated=len(rows) > max_rows,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
