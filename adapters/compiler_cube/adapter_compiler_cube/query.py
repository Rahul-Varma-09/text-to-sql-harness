"""QueryPlan -> Cube REST query, and Cube's parameterised SQL -> the statement the source runs.
Pure functions: no I/O, so they are snapshot-tested in T1."""

from typing import Any

from harness.core import (
    DimensionType,
    Filter,
    FilterOp,
    PlannedMember,
    QueryFailedError,
    QueryPlan,
    Scalar,
)

_TIME_OPS = {
    FilterOp.GT: "afterDate",
    FilterOp.GTE: "afterOrOnDate",
    FilterOp.LT: "beforeDate",
    FilterOp.LTE: "beforeOrOnDate",
}
_OPS = {
    FilterOp.EQUALS: "equals",
    FilterOp.IN: "equals",  # several values: IN
    FilterOp.NOT_EQUALS: "notEquals",
    FilterOp.NOT_IN: "notEquals",
    FilterOp.GT: "gt",
    FilterOp.GTE: "gte",
    FilterOp.LT: "lt",
    FilterOp.LTE: "lte",
    FilterOp.CONTAINS: "contains",
}


def cube_value(value: Scalar) -> str:
    """Cube takes filter values as strings; booleans as ``true`` / ``false``."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _filter(condition: Filter, member: PlannedMember) -> dict[str, Any]:
    name, op = condition.member, condition.op
    values = [cube_value(v) for v in condition.values]
    if op is FilterOp.IS_SET:
        return {"member": name, "operator": "set"}
    if op is FilterOp.IS_NOT_SET:
        return {"member": name, "operator": "notSet"}
    if member.type is DimensionType.TIME:
        if op is FilterOp.EQUALS:
            return {"member": name, "operator": "inDateRange", "values": [values[0], values[0]]}
        if op is FilterOp.BETWEEN:
            return {"member": name, "operator": "inDateRange", "values": values}
        if op in _TIME_OPS:
            return {"member": name, "operator": _TIME_OPS[op], "values": values}
        raise QueryFailedError(f"{op.value} does not apply to the time dimension {name}")
    if op is FilterOp.BETWEEN:
        return {
            "and": [
                {"member": name, "operator": "gte", "values": [values[0]]},
                {"member": name, "operator": "lte", "values": [values[1]]},
            ]
        }
    return {"member": name, "operator": _OPS[op], "values": values}


def to_cube_query(plan: QueryPlan) -> dict[str, Any]:
    """The Cube query for a plan. Filters on metrics become HAVING conditions in Cube; with no
    sort asked for, a time trend is ordered oldest first."""
    ir = plan.ir
    query: dict[str, Any] = {
        "measures": list(ir.metrics),
        "dimensions": list(ir.dimensions),
        "filters": [_filter(f, plan.members[f.member]) for f in ir.filters],
        "timeDimensions": [],
        "limit": plan.fetch_limit,
        "timezone": plan.timezone,
    }
    if plan.window is not None:
        window: dict[str, Any] = {
            "dimension": plan.window.dimension,
            "dateRange": [plan.window.start.isoformat(), plan.window.end.isoformat()],
        }
        if plan.window.granularity is not None:
            window["granularity"] = plan.window.granularity.value
        query["timeDimensions"].append(window)
    if plan.join_paths:  # asked from a bridge entity none of the members is on
        query["joinHints"] = [list(path) for path in plan.join_paths]
    if ir.order_by:
        query["order"] = [[o.member, o.direction.value] for o in ir.order_by]
    elif plan.window is not None and plan.window.granularity is not None:
        query["order"] = [[plan.window.dimension, "asc"]]  # a trend reads oldest first
    # else no "order": Cube's default, the first measure descending (an empty list would
    # mean no ordering at all, and rows in whatever order the source returns them)
    return query


POSITIONAL_ENGINES = frozenset({"postgres"})
"""Engines whose Cube driver numbers its placeholders (``$1``); the others send ``?``."""


def _literal(value: object, engine: str = "clickhouse") -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if engine in POSITIONAL_ENGINES:  # standard strings: a quote doubles, a backslash is text
        return "'" + str(value).replace("'", "''") + "'"
    text = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{text}'"


def inline_params(sql: str, params: list[object], engine: str = "clickhouse") -> str:
    """Put Cube's parameters into the SQL as quoted literals, the way Cube's driver for
    ``engine`` sends them: ClickHouse's ``?`` in order, Postgres' numbered ``$1`` (each may
    appear more than once). A placeholder inside a quoted string or identifier is left alone;
    every parameter must be used."""
    positional = engine in POSITIONAL_ENGINES
    escapes = not positional  # Postgres strings don't escape with a backslash
    out: list[str] = []
    quote: str | None = None
    remaining = iter(params)
    used: set[int] = set()
    i = 0
    while i < len(sql):
        char = sql[i]
        if quote is not None:
            out.append(char)
            if escapes and char == "\\" and i + 1 < len(sql):
                out.append(sql[i + 1])
                i += 1
            elif char == quote:
                quote = None
        elif char in "'\"" or (char == "`" and not positional):
            quote = char
            out.append(char)
        elif positional and char == "$" and i + 1 < len(sql) and sql[i + 1].isdigit():
            end = i + 1
            while end < len(sql) and sql[end].isdigit():
                end += 1
            index = int(sql[i + 1 : end]) - 1
            if not 0 <= index < len(params):
                raise QueryFailedError("Cube's SQL has more placeholders than parameters")
            out.append(_literal(params[index], engine))
            used.add(index)
            i = end
            continue
        elif not positional and char == "?":
            try:
                out.append(_literal(next(remaining), engine))
            except StopIteration:
                raise QueryFailedError("Cube's SQL has more placeholders than parameters") from None
            used.add(len(used))
        else:
            out.append(char)
        i += 1
    if len(used) != len(params):
        raise QueryFailedError("Cube's SQL has fewer placeholders than parameters")
    return "".join(out)
