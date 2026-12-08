"""Repairs for L2's SQL in code (P5.2): what a mechanical rewrite can fix is fixed here, before
any model is asked again.

Each fix is a sqlglot rewrite of the parsed statement, in the source's dialect:

- ``final``: ClickHouse tables whose engine collapses rows (``ReplacingMergeTree``,
  ``CollapsingMergeTree``, ``VersionedCollapsingMergeTree``) are read with ``FINAL``, so each
  row counts once. The validator can't see this mistake (the SQL is valid and allowed), so it
  is applied to every statement, not only refused ones.
- ``qualify``: a table written without its database (``order_summary``) or in another case
  gets the schema's name (``silver.order_summary``), when exactly one shown table has it.
- ``limit``: no literal LIMIT on the outermost SELECT gets ``LIMIT <row limit>``; one above
  the row limit is lowered to it.
- ``clauses``: ``SETTINGS`` and ``FORMAT`` are dropped.

What a rewrite can't fix (a table outside the schema, a write, a table function, a column
that doesn't exist, a query too costly) goes back to the model with the validator's findings,
up to ``QUERY_REPAIR_MAX`` times (``SqlLane.write``)."""

import logging
from collections.abc import Iterable
from typing import Final

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from harness.core import CoreModel
from harness.query.sqlcheck import DIALECTS, SqlIssue, SqlIssueCode

log = logging.getLogger(__name__)

COLLAPSING: Final = ("ReplacingMergeTree", "CollapsingMergeTree", "VersionedCollapsingMergeTree")
"""ClickHouse engines whose rows only collapse at merge time: read with FINAL."""

UNREPAIRABLE: Final = frozenset(
    {SqlIssueCode.NO_ROLE, SqlIssueCode.ROLE_NOT_ALLOWED, SqlIssueCode.ENGINE}
)
"""Issues about who asks and where, not about the SQL: no rewrite or model turn fixes them."""


class SqlFix(CoreModel):
    sql: str
    applied: tuple[str, ...] = ()
    """The fixes that changed the statement (``final``, ``qualify``, ``limit``, ``clauses``)."""

    @property
    def changed(self) -> bool:
        return bool(self.applied)


def repairable(issues: Iterable[SqlIssue]) -> bool:
    """Whether another attempt at the SQL could pass: no issue is about the role or engine."""
    return not any(i.code in UNREPAIRABLE for i in issues)


def _collapses(engine: str) -> bool:
    return any(engine.replace("Shared", "").startswith(e) for e in COLLAPSING)


def fix_sql(
    sql: str,
    engine: str,
    *,
    tables: dict[str, str],
    max_limit: int,
) -> SqlFix:
    """The statement with every fix that applies. ``engine``: the source adapter
    (``clickhouse``); ``tables``: each shown table (``db.table`` as the schema writes it) and its
    storage engine. A statement that doesn't parse, or isn't one SELECT, comes back as it is."""
    dialect = DIALECTS.get(engine)
    if dialect is None:
        return SqlFix(sql=sql)
    try:
        parsed = [p for p in sqlglot.parse(sql, read=dialect) if p is not None]
    except SqlglotError:
        return SqlFix(sql=sql)
    if len(parsed) != 1 or not isinstance(parsed[0], exp.Select):
        return SqlFix(sql=sql)
    root = parsed[0]
    applied: list[str] = []
    if _qualify(root, tables):
        applied.append("qualify")
    if engine == "clickhouse" and _final(root, tables):
        applied.append("final")
    if _clauses(root):
        applied.append("clauses")
    if _limit(root, max_limit):
        applied.append("limit")
    if not applied:
        return SqlFix(sql=sql)
    return SqlFix(sql=root.sql(dialect=dialect), applied=tuple(applied))


def _qualify(root: exp.Select, tables: dict[str, str]) -> bool:
    by_name: dict[str, list[str]] = {}
    for name in tables:
        by_name.setdefault(name.rsplit(".", 1)[-1].lower(), []).append(name)
    exact = {name.lower(): name for name in tables}
    ctes = {cte.alias_or_name.lower() for cte in root.find_all(exp.CTE)}
    changed = False
    for table in root.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue
        name = table.name.lower()
        written = f"{table.db}.{table.name}" if table.db else table.name
        if table.db:
            target = exact.get(written.lower())
        elif name in ctes:
            continue
        else:
            candidates = by_name.get(name, [])
            target = candidates[0] if len(candidates) == 1 else None
        if target is None or target == written:
            continue
        db, _, bare = target.rpartition(".")
        table.set("db", exp.to_identifier(db))
        table.set("this", exp.to_identifier(bare))
        changed = True
    return changed


def _final(root: exp.Select, tables: dict[str, str]) -> bool:
    engines = {name.lower(): engine for name, engine in tables.items()}
    changed = False
    for table in list(root.find_all(exp.Table)):
        if isinstance(table.parent, exp.Final) or not table.db:
            continue
        if not _collapses(engines.get(f"{table.db}.{table.name}".lower(), "")):
            continue
        table.replace(exp.Final(this=table.copy()))
        changed = True
    return changed


def _clauses(root: exp.Select) -> bool:
    changed = False
    for node in root.walk():
        if isinstance(node, exp.Select):
            for arg in ("settings", "format"):
                if node.args.get(arg) is not None:
                    node.set(arg, None)
                    changed = True
    return changed


def _limit(root: exp.Select, max_limit: int) -> bool:
    limit = root.args.get("limit")
    value = limit.expression if isinstance(limit, exp.Limit) else None
    if isinstance(value, exp.Literal) and value.is_int:
        if int(value.this) <= max_limit:
            return False
    elif limit is not None:
        return False  # LIMIT with an expression: the model has to say what it meant
    root.set("limit", exp.Limit(expression=exp.Literal.number(max_limit)))
    return True


def repair_prompt(sql: str, issues: Iterable[SqlIssue]) -> str:
    """The model's next turn: what the validator found in its SQL."""
    found = "\n".join(
        f"- {i.code.value}: {i.message}" + (f" ({i.detail})" if i.detail else "") for i in issues
    )
    return (
        "The SQL validator refused this query, so it was not run:\n"
        f"{sql}\n\nWhat it found:\n{found}\n\n"
        "Fix these and answer again as JSON, with the whole corrected query. Use only the "
        "tables and columns in the schema; if the question can't be answered from them, answer "
        "cannot_answer."
    )
