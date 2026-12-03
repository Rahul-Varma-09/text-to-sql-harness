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
    if ir.order_by:
        query["order"] = [[o.member, o.direction.value] for o in ir.order_by]
    elif plan.window is not None and plan.window.granularity is not None:
        query["order"] = [[plan.window.dimension, "asc"]]  # a trend reads oldest first
    # else no "order": Cube's default, the first measure descending (an empty list would
    # mean no ordering at all, and rows in whatever order the source returns them)
    return query


def _literal(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    text = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{text}'"


def inline_params(sql: str, params: list[object]) -> str:
    """Put Cube's ``?`` parameters into the SQL as quoted literals, the way Cube's ClickHouse
    driver sends them; a ``?`` inside a quoted string or identifier is left alone."""
    out: list[str] = []
    quote: str | None = None
    remaining = iter(params)
    used = 0
    i = 0
    while i < len(sql):
        char = sql[i]
        if quote is not None:
            out.append(char)
            if char == "\\" and i + 1 < len(sql):
                out.append(sql[i + 1])
                i += 1
            elif char == quote:
                quote = None
        elif char in "'\"`":
            quote = char
            out.append(char)
        elif char == "?":
            try:
                out.append(_literal(next(remaining)))
            except StopIteration:
                raise QueryFailedError("Cube's SQL has more placeholders than parameters") from None
            used += 1
        else:
            out.append(char)
        i += 1
    if used != len(params):
        raise QueryFailedError("Cube's SQL has fewer placeholders than parameters")
    return "".join(out)
