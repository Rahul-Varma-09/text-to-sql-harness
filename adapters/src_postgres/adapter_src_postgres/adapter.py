"""SourceAdapter for Postgres (P1.4) over psycopg's async connection.

- introspect: the catalog (``pg_class``, ``pg_attribute``, ``pg_constraint``) of every
  non-system schema the user may SELECT from: tables (partitioned and foreign ones too, not
  partitions), views and materialized views, with column types as ``format_type`` writes
  them, comments, primary keys and the foreign keys Postgres declares;
- profile: one pass over a ``LIMIT`` sample: nulls, exact distinct counts within the sample,
  min and max for ordered types, and the most frequent values;
- read_query_log: SELECTs from ``pg_stat_statements`` in this database (statements are
  normalised, constants as ``$1``; ``executed_at`` is when its statistics started). No
  extension, or no right to read it, gives an empty log;
- explain: ``EXPLAIN (FORMAT JSON, VERBOSE)``: a sequential scan reads its whole table (the
  table's row estimate), an index scan the rows it returns;
- execute: in a READ ONLY transaction with ``statement_timeout``, fetching one row past the
  cap to know the result was cut.

Queries run as the DSN's user. A principal may use the source only with the database role the
source is configured for (``SOURCE__<ID>__ROLE``), as with ClickHouse; users' own roles reach
Postgres through Cube, which connects as each role (P5.3) so row-level security applies.
"""

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, LiteralString, cast

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from adapter_src_postgres.parsing import (
    KINDS,
    Connection,
    has_equality,
    is_comparable,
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
    ForeignKey,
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

log = logging.getLogger(__name__)

ENGINE = "postgres"

_OBJECTS: LiteralString = """
SELECT c.oid, n.nspname, c.relname, c.relkind, coalesce(obj_description(c.oid, 'pg_class'), ''),
       c.reltuples::bigint
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'f', 'v', 'm')
  AND NOT c.relispartition
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_%'
  AND has_table_privilege(c.oid, 'SELECT')
  AND NOT EXISTS (  -- an extension's own views (pg_stat_statements) aren't data
    SELECT 1 FROM pg_depend d
    WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e'
  )
ORDER BY n.nspname, c.relname
"""

_COLUMNS: LiteralString = """
SELECT a.attrelid, a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
       coalesce(col_description(a.attrelid, a.attnum), '')
FROM pg_attribute a
WHERE a.attrelid = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attrelid, a.attnum
"""

_KEYS: LiteralString = """
SELECT con.conrelid, con.contype,
       (SELECT array_agg(a.attname ORDER BY k.ord)
          FROM unnest(con.conkey) WITH ORDINALITY AS k(num, ord)
          JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.num),
       fn.nspname, fc.relname,
       (SELECT array_agg(a.attname ORDER BY k.ord)
          FROM unnest(con.confkey) WITH ORDINALITY AS k(num, ord)
          JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.num)
FROM pg_constraint con
LEFT JOIN pg_class fc ON fc.oid = con.confrelid
LEFT JOIN pg_namespace fn ON fn.oid = fc.relnamespace
WHERE con.contype IN ('p', 'f') AND con.conrelid = ANY(%s)
ORDER BY con.conrelid, con.conname
"""

_RELATION_COLUMNS: LiteralString = """
SELECT a.attname, format_type(a.atttypid, a.atttypmod)
FROM pg_attribute a
WHERE a.attrelid = to_regclass(%s) AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attnum
"""

_STATEMENTS_SCHEMA: LiteralString = """
SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
WHERE e.extname = 'pg_stat_statements'
"""
"""Where pg_stat_statements lives in this database: named, so no search_path hides it."""
_QUERY_LOG: LiteralString = """
SELECT s.query, s.stats_since, s.mean_exec_time, r.rolname
FROM {schema}.pg_stat_statements s
JOIN pg_database d ON d.oid = s.dbid
LEFT JOIN pg_roles r ON r.oid = s.userid
WHERE d.datname = current_database()
  AND s.query ~* '^\\s*(with|select)\\M'
  AND s.stats_since >= %s
ORDER BY s.stats_since, s.queryid
LIMIT %s
"""

_SCAN_NODES = frozenset({"Seq Scan", "Parallel Seq Scan"})


def _table(ref: ObjectRef) -> sql.Composed:
    return sql.SQL("{}.{}").format(sql.Identifier(ref.namespace), sql.Identifier(ref.name))


def _regclass(ref: ObjectRef) -> str:
    return (
        sql.SQL("{}.{}").format(sql.Identifier(ref.namespace), sql.Identifier(ref.name)).as_string()
    )


def _scans(node: Mapping[str, Any]) -> list[tuple[str, str, str, float]]:
    """(node type, schema, relation, planned rows) of every relation a plan node reads."""
    found = []
    if "Relation Name" in node:
        found.append(
            (
                str(node.get("Node Type", "")),
                str(node.get("Schema", "")),
                str(node["Relation Name"]),
                float(node.get("Plan Rows", 0)),
            )
        )
    for child in node.get("Plans", ()) or ():
        found += _scans(child)
    return found


class PostgresSourceAdapter:
    def __init__(
        self,
        source_id: str,
        connection: Connection,
        *,
        db_role: str | None,
        clock: Clock,
        profile_top_k: int,
        connect_timeout_s: float,
    ) -> None:
        self._source_id = source_id
        self._conn_info = connection
        self._db_role = db_role
        self._clock = clock
        self._top_k = profile_top_k
        self._connect_timeout = connect_timeout_s
        self._conn: psycopg.AsyncConnection[TupleRow] | None = None
        self._lock = asyncio.Lock()

    @property
    def source_id(self) -> str:
        return self._source_id

    @property
    def engine(self) -> str:
        return ENGINE

    @property
    def database(self) -> str:
        return self._conn_info.database

    # ---------------------------------------------------------------- plumbing

    async def _connection(self) -> psycopg.AsyncConnection[TupleRow]:
        if self._conn is None or self._conn.closed:
            try:
                self._conn = await psycopg.AsyncConnection.connect(
                    autocommit=True,
                    **self._conn_info.conninfo(connect_timeout_s=self._connect_timeout),
                )
            except (psycopg.Error, OSError) as exc:
                raise translate(exc) from exc
        return self._conn

    async def _fetch(
        self,
        statement: str | sql.Composable,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
        *,
        read_only: bool = False,
        timeout_s: float | None = None,
        max_rows: int | None = None,
    ) -> tuple[list[tuple[Any, ...]], list[tuple[str, str]]]:
        """Rows (all, or ``max_rows``) and (name, type) of each result column. A read-only
        statement runs in its own READ ONLY transaction, with a time limit when given."""
        async with self._lock:
            conn = await self._connection()
            try:
                async with conn.transaction(), conn.cursor() as cur:
                    if read_only:
                        await cur.execute("SET TRANSACTION READ ONLY")
                    if timeout_s is not None:
                        await cur.execute(
                            "SELECT set_config('statement_timeout', %s, true)",
                            (str(max(1, round(timeout_s * 1000))),),
                        )
                    await cur.execute(cast(Any, statement), params or None)
                    if cur.description is None:
                        return [], []
                    rows = await (cur.fetchmany(max_rows) if max_rows else cur.fetchall())
                    types = conn.adapters.types
                    columns = [
                        (
                            d.name,
                            info.name if (info := types.get(d.type_code)) else str(d.type_code),
                        )
                        for d in cur.description
                    ]
                    return [tuple(r) for r in rows], columns
            except psycopg.Error as exc:
                if conn.closed or isinstance(exc, psycopg.OperationalError):
                    self._conn = None
                raise translate(exc) from exc

    async def _rows(
        self, statement: str | sql.Composable, params: Sequence[Any] | None = None
    ) -> list[tuple[Any, ...]]:
        rows, _ = await self._fetch(statement, params)
        return rows

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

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
            ((version,),) = await self._rows("SELECT current_setting('server_version')")
            objects = await self._rows(_OBJECTS)
        except HarnessError as exc:
            return ConnectionCheck(ok=False, detail=str(exc))
        schemas = sorted({row[1] for row in objects})
        where = f" in {', '.join(schemas)}" if schemas else ""
        return ConnectionCheck(
            ok=True,
            detail=f"PostgreSQL {version}, {len(objects)} tables{where} of {self.database}",
        )

    async def introspect(self) -> Sequence[SourceObject]:
        objects = await self._rows(_OBJECTS)
        oids = [row[0] for row in objects]
        columns: dict[int, list[ColumnInfo]] = {}
        for oid, name, native_type, nullable, comment in await self._rows(_COLUMNS, (oids,)):
            columns.setdefault(oid, []).append(
                ColumnInfo(name=name, native_type=native_type, nullable=nullable, comment=comment)
            )
        primary: dict[int, tuple[str, ...]] = {}
        foreign: dict[int, list[ForeignKey]] = {}
        for oid, kind, cols, ref_schema, ref_table, ref_cols in await self._rows(_KEYS, (oids,)):
            if kind == "p" and cols:
                primary[oid] = tuple(cols)
            elif kind == "f" and cols and ref_cols and ref_table:
                foreign.setdefault(oid, []).append(
                    ForeignKey(
                        columns=tuple(cols),
                        references=ObjectRef(namespace=ref_schema, name=ref_table),
                        referenced_columns=tuple(ref_cols),
                    )
                )
        found = []
        for oid, schema, name, relkind, comment, reltuples in objects:
            if oid not in columns:
                continue  # no columns (a table with none): nothing to read
            kind = KINDS[relkind]
            found.append(
                SourceObject(
                    ref=ObjectRef(namespace=schema, name=name),
                    kind=kind,
                    columns=tuple(columns[oid]),
                    primary_key=primary.get(oid, ()),
                    foreign_keys=tuple(foreign.get(oid, ())),
                    # -1: never analysed; views have no estimate
                    estimated_rows=reltuples if relkind in "rpm" and reltuples >= 0 else None,
                    comment=comment,
                )
            )
        return tuple(found)

    async def _relation_columns(self, ref: ObjectRef) -> list[tuple[str, str]]:
        rows = await self._rows(_RELATION_COLUMNS, (_regclass(ref),))
        if not rows:
            raise QueryFailedError(f"unknown object {ref.namespace}.{ref.name}")
        return [(name, native_type) for name, native_type in rows]

    async def profile(self, ref: ObjectRef, sample_rows: int) -> Sequence[ColumnProfile]:
        columns = await self._relation_columns(ref)
        select: list[sql.Composable] = [sql.SQL("count(*)")]
        for name, native_type in columns:
            column = sql.Identifier(name)
            value = column if has_equality(native_type) else sql.SQL("{}::text").format(column)
            select.append(sql.SQL("count(*) FILTER (WHERE {} IS NULL)").format(column))
            select.append(sql.SQL("count(DISTINCT {})").format(value))
            if is_comparable(native_type):
                select += [sql.SQL("min({})").format(column), sql.SQL("max({})").format(column)]
            else:
                select += [sql.SQL("NULL"), sql.SQL("NULL")]
            if is_comparable(native_type) or native_type == "boolean":
                select.append(
                    sql.SQL(
                        "(SELECT json_agg(json_build_array(t.v, t.n)) FROM "
                        "(SELECT {col} AS v, count(*) AS n FROM sample WHERE {col} IS NOT NULL "
                        "GROUP BY {col} ORDER BY n DESC, v LIMIT {k}) t)"
                    ).format(col=column, k=sql.Literal(self._top_k))
                )
            else:
                select.append(sql.SQL("NULL"))
        statement = sql.SQL(
            "WITH sample AS MATERIALIZED (SELECT {cols} FROM {table} LIMIT {n}) "
            "SELECT {select} FROM sample"
        ).format(
            cols=sql.SQL(", ").join(sql.Identifier(n) for n, _ in columns),
            table=_table(ref),
            n=sql.Literal(sample_rows),
            select=sql.SQL(", ").join(select),
        )
        ((sampled, *values),) = await self._rows(statement)
        profiles = []
        for i, (name, _) in enumerate(columns):
            nulls, distinct, low, high, top = values[i * 5 : i * 5 + 5]
            profiles.append(
                ColumnProfile(
                    column=name,
                    null_fraction=(int(nulls) / sampled) if sampled else 0.0,
                    distinct_estimate=int(distinct),
                    min_value=to_scalar(low),
                    max_value=to_scalar(high),
                    top_values=tuple(
                        (seen, int(count))
                        for item, count in (top or ())
                        if (seen := to_scalar(item)) is not None
                    ),
                    sampled_rows=int(sampled),
                )
            )
        return tuple(profiles)

    async def read_query_log(self, since: datetime, limit: int) -> Sequence[QueryLogEntry]:
        try:
            schema = await self._rows(_STATEMENTS_SCHEMA)
            if not schema:
                log.info("no pg_stat_statements in source %s: no query log", self._source_id)
                return ()
            statement = sql.SQL(_QUERY_LOG).format(schema=sql.Identifier(schema[0][0]))
            rows = await self._rows(statement, (since.astimezone(UTC), limit))
        except QueryFailedError as exc:  # no pg_stat_statements here
            log.info("no query log for source %s: %s", self._source_id, exc)
            return ()
        except AccessDeniedError as exc:
            log.info("the query log of source %s isn't readable: %s", self._source_id, exc)
            return ()
        return tuple(
            QueryLogEntry(
                statement=statement,
                executed_at=at if at.tzinfo else at.replace(tzinfo=UTC),
                duration_ms=max(0, round(mean_ms or 0)),
                user=user or None,
            )
            for statement, at, mean_ms, user in rows
            if statement and statement.strip()
        )

    async def value_overlap(
        self,
        child: ObjectRef,
        child_column: str,
        parent: ObjectRef,
        parent_column: str,
        sample_rows: int,
    ) -> ValueOverlap:
        # compared as text, so keys of different types (an integer id, its text copy) match
        statement = sql.SQL(
            "SELECT count(DISTINCT v), "
            "count(DISTINCT v) FILTER (WHERE v IN (SELECT {p}::text FROM {parent})), count(*) "
            "FROM (SELECT {c}::text AS v FROM {child} WHERE {c} IS NOT NULL LIMIT {n}) s"
        ).format(
            p=sql.Identifier(parent_column),
            parent=_table(parent),
            c=sql.Identifier(child_column),
            child=_table(child),
            n=sql.Literal(sample_rows),
        )
        ((distinct, matched, sampled),) = await self._rows(statement)
        return ValueOverlap(
            child_distinct=int(distinct), matched=int(matched), sampled_rows=int(sampled)
        )

    async def explain(self, query: CompiledQuery, principal: Principal) -> ExplainResult:
        self._require_role(principal)
        params = dict(query.parameters) or None
        rows, _ = await self._fetch(
            f"EXPLAIN (FORMAT JSON, VERBOSE) {query.statement}", params, read_only=True
        )
        plan = rows[0][0][0]["Plan"] if rows and rows[0] and rows[0][0] else {}
        scans = _scans(plan)
        full = {(s, r) for kind, s, r, _ in scans if kind in _SCAN_NODES}
        sizes: dict[tuple[str, str], float] = {}
        if full:
            for schema, name, size in await self._rows(
                "SELECT n.nspname, c.relname, greatest(c.reltuples, 0) FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE (n.nspname, c.relname) IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
                ([s for s, _ in full], [r for _, r in full]),
            ):
                sizes[schema, name] = float(size)
        scanned = sum(
            sizes.get((s, r), rows_) if kind in _SCAN_NODES else rows_
            for kind, s, r, rows_ in scans
        )
        text, _ = await self._fetch(f"EXPLAIN {query.statement}", params, read_only=True)
        return ExplainResult(
            estimated_rows_scanned=round(scanned) if scans else None,
            plan="\n".join(str(r[0]) for r in text),
        )

    async def execute(
        self, query: CompiledQuery, principal: Principal, max_rows: int, timeout_s: float
    ) -> QueryResult:
        self._require_role(principal)
        started = time.monotonic()
        try:
            rows, columns = await asyncio.wait_for(
                self._fetch(
                    query.statement,
                    dict(query.parameters) or None,
                    read_only=True,
                    timeout_s=timeout_s,
                    max_rows=max_rows + 1,
                ),
                timeout=timeout_s + self._connect_timeout,
            )
        except TimeoutError as exc:
            raise SourceUnavailableError(f"no answer from Postgres within {timeout_s}s") from exc
        converted = [tuple(to_scalar(v) for v in row) for row in rows]
        return QueryResult(
            columns=tuple(ResultColumn(name=n, native_type=t) for n, t in columns),
            rows=tuple(converted[:max_rows]),
            truncated=len(converted) > max_rows,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
