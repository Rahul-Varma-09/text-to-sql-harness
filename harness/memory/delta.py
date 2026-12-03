"""IR deltas (P3.9): a follow-up as a change to the previous query, and the merge that applies
it. "Now by vehicle type", "same for Pune", "only last week", "top 5" each change one or two
parts of a query whose other parts carry over; the small model writes only the change, and
this merge applies it the same way every time.

Rules, applied in this order:

- **metrics / dimensions:** ``replace_*`` sets the list outright; otherwise ``remove_*``
  drops members and ``add_*`` appends new ones (in order, once each).
- **filters:** ``remove_filters`` drops every filter on those members; ``set_filters``
  replaces any filter on the same member ("same for Pune" swaps the city, it doesn't add a
  second city filter), or adds one.
- **time:** ``clear_time`` drops the window; ``time`` replaces it whole; ``period`` keeps the
  window's dimension and bucket and changes only the dates ("only last week");
  ``granularity`` / ``clear_granularity`` change only the bucket ("by month").
- **order and limit:** ``order_by`` replaces the sort (an empty list clears it); sort keys
  no longer selected are dropped; ``limit`` / ``clear_limit`` set or clear the row limit.

The merged query must still be a valid QueryIR (at least one member, no member twice, the
time dimension not also a dimension); when it isn't, the merge says why. The members
themselves are checked against the semantic model by ``validate_ir``, after the merge."""

from typing import Self

from pydantic import PositiveInt, ValidationError, model_validator

from harness.core import (
    CoreModel,
    Filter,
    Granularity,
    HarnessError,
    Member,
    OrderBy,
    Period,
    QueryIR,
    TimeWindow,
)


class MergeError(HarnessError):
    """The delta can't be applied to the query, or the result is not a valid query."""


class IRDelta(CoreModel):
    replace_metrics: tuple[Member, ...] | None = None
    add_metrics: tuple[Member, ...] = ()
    remove_metrics: tuple[Member, ...] = ()
    replace_dimensions: tuple[Member, ...] | None = None
    add_dimensions: tuple[Member, ...] = ()
    remove_dimensions: tuple[Member, ...] = ()
    set_filters: tuple[Filter, ...] = ()
    remove_filters: tuple[Member, ...] = ()
    time: TimeWindow | None = None
    period: Period | None = None
    granularity: Granularity | None = None
    clear_granularity: bool = False
    clear_time: bool = False
    order_by: tuple[OrderBy, ...] | None = None
    limit: PositiveInt | None = None
    clear_limit: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        clashes = [
            ("time", "clear_time", self.time is not None and self.clear_time),
            ("period", "clear_time", self.period is not None and self.clear_time),
            ("time", "period", self.time is not None and self.period is not None),
            ("granularity", "clear_granularity", bool(self.granularity) and self.clear_granularity),
            ("limit", "clear_limit", self.limit is not None and self.clear_limit),
            (
                "replace_metrics",
                "add_metrics/remove_metrics",
                self.replace_metrics is not None and bool(self.add_metrics or self.remove_metrics),
            ),
            (
                "replace_dimensions",
                "add_dimensions/remove_dimensions",
                self.replace_dimensions is not None
                and bool(self.add_dimensions or self.remove_dimensions),
            ),
        ]
        for first, second, clash in clashes:
            if clash:
                raise ValueError(f"a delta can't set both {first} and {second}")
        return self


class MergeResult(CoreModel):
    ir: QueryIR
    changes: tuple[str, ...]
    """What changed, one line each, for the trace and the answer ("added dimension ...")."""


def _members(
    current: tuple[str, ...],
    replace: tuple[str, ...] | None,
    add: tuple[str, ...],
    remove: tuple[str, ...],
    kind: str,
    changes: list[str],
) -> tuple[str, ...]:
    if replace is not None:
        result = tuple(dict.fromkeys(replace))
        if result != current:
            changes.append(
                f"{kind}s: {', '.join(result) or 'none'} (was {', '.join(current) or 'none'})"
            )
        return result
    kept = [m for m in current if m not in remove]
    for member in remove:
        if member in current:
            changes.append(f"removed {kind} {member}")
    for member in add:
        if member not in kept:
            kept.append(member)
            changes.append(f"added {kind} {member}")
    return tuple(kept)


def _filter_text(condition: Filter) -> str:
    values = ", ".join(str(v) for v in condition.values)
    return f"{condition.member} {condition.op.value}{f' {values}' if values else ''}"


def merge(base: QueryIR, delta: IRDelta) -> MergeResult:
    changes: list[str] = []
    metrics = _members(
        base.metrics,
        delta.replace_metrics,
        delta.add_metrics,
        delta.remove_metrics,
        "metric",
        changes,
    )
    dimensions = _members(
        base.dimensions,
        delta.replace_dimensions,
        delta.add_dimensions,
        delta.remove_dimensions,
        "dimension",
        changes,
    )

    replaced = {f.member for f in delta.set_filters}
    filters: list[Filter] = []
    for condition in base.filters:
        if condition.member in delta.remove_filters:
            changes.append(f"dropped filter {_filter_text(condition)}")
        elif condition.member in replaced:
            continue  # replaced below, reported there
        else:
            filters.append(condition)
    before = {f.member: f for f in base.filters}
    for condition in delta.set_filters:
        filters.append(condition)
        old = before.get(condition.member)
        if old is None:
            changes.append(f"added filter {_filter_text(condition)}")
        elif old != condition:
            changes.append(f"filter {_filter_text(condition)} (was {_filter_text(old)})")

    time = base.time
    if delta.clear_time:
        if time is not None:
            changes.append("dropped the time window")
        time = None
    elif delta.time is not None:
        time = delta.time
        changes.append(f"time window: {delta.time.dimension}, {_period_text(delta.time.period)}")
    elif delta.period is not None:
        if time is None:
            raise MergeError("the query has no time window to change the period of")
        time = time.model_copy(update={"period": delta.period})
        changes.append(f"period: {_period_text(delta.period)}")
    if delta.granularity is not None or delta.clear_granularity:
        if time is None:
            raise MergeError("the query has no time window to bucket")
        bucket = None if delta.clear_granularity else delta.granularity
        if bucket != time.granularity:
            changes.append(f"time bucket: {bucket.value if bucket else 'none'}")
        time = time.model_copy(update={"granularity": bucket})

    selected = {*metrics, *dimensions, *([time.dimension] if time else [])}
    order = base.order_by if delta.order_by is None else delta.order_by
    if delta.order_by is not None and delta.order_by != base.order_by:
        sort = ", ".join(f"{o.member} {o.direction.value}" for o in delta.order_by) or "none"
        changes.append(f"sorted by {sort}")
    dropped = [o.member for o in order if o.member not in selected]
    if dropped:
        changes.append(f"no longer sorted by {', '.join(dropped)}")
    order = tuple(o for o in order if o.member in selected)

    limit = base.limit
    if delta.clear_limit and limit is not None:
        changes.append("no row limit")
        limit = None
    elif delta.limit is not None and delta.limit != limit:
        changes.append(f"limit {delta.limit}")
        limit = delta.limit

    try:
        ir = QueryIR(
            metrics=metrics,
            dimensions=dimensions,
            filters=tuple(filters),
            time=time,
            order_by=order,
            limit=limit,
        )
    except ValidationError as exc:
        reasons = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())
        raise MergeError(f"the follow-up leaves an invalid query: {reasons}") from exc
    return MergeResult(ir=ir, changes=tuple(changes))


def _period_text(period: Period) -> str:
    if period.kind == "absolute":
        return f"{period.start.isoformat()} to {period.end.isoformat()}"
    current = ", including the current one" if period.include_current else ""
    return f"last {period.count} {period.unit.value}(s){current}"
