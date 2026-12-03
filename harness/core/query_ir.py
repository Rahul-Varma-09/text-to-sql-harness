"""QueryIR: the engine-neutral question the small model produces and compilers consume.

The IR names semantic-layer members (``orders.revenue``), never tables or SQL. These
validators check shape only; ``validate_ir`` (P3.1) checks members against the semantic store.
"""

from datetime import date
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, PositiveInt, model_validator

from harness.core._base import CoreModel, Member, Scalar


class Granularity(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


class FilterOp(StrEnum):
    EQUALS = "equals"
    NOT_EQUALS = "not_equals"
    IN = "in"
    NOT_IN = "not_in"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    BETWEEN = "between"
    CONTAINS = "contains"
    IS_SET = "is_set"
    IS_NOT_SET = "is_not_set"


# (minimum, maximum) number of values each operator takes; None = unbounded.
_ARITY: dict[FilterOp, tuple[int, int | None]] = {
    FilterOp.EQUALS: (1, 1),
    FilterOp.NOT_EQUALS: (1, 1),
    FilterOp.IN: (1, None),
    FilterOp.NOT_IN: (1, None),
    FilterOp.GT: (1, 1),
    FilterOp.GTE: (1, 1),
    FilterOp.LT: (1, 1),
    FilterOp.LTE: (1, 1),
    FilterOp.BETWEEN: (2, 2),
    FilterOp.CONTAINS: (1, 1),
    FilterOp.IS_SET: (0, 0),
    FilterOp.IS_NOT_SET: (0, 0),
}


class Filter(CoreModel):
    member: Member
    op: FilterOp
    values: tuple[Scalar, ...] = ()

    @model_validator(mode="after")
    def _arity(self) -> Self:
        low, high = _ARITY[self.op]
        count = len(self.values)
        if count < low or (high is not None and count > high):
            expected = str(low) if low == high else f"at least {low}"
            raise ValueError(f"{self.op} takes {expected} value(s), got {count}")
        return self


class AbsoluteRange(CoreModel):
    """Inclusive calendar dates."""

    kind: Literal["absolute"] = "absolute"
    start: date
    end: date

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.start > self.end:
            raise ValueError("start must not be after end")
        return self


class RelativeRange(CoreModel):
    """``count`` whole ``unit``s back from today; ``include_current`` adds the current one.

    last 30 days = (day, 30); last month = (month, 1); this month = (month, 1, current).
    """

    kind: Literal["relative"] = "relative"
    unit: Granularity
    count: PositiveInt
    include_current: bool = False


Period = Annotated[AbsoluteRange | RelativeRange, Field(discriminator="kind")]


class TimeWindow(CoreModel):
    dimension: Member
    period: Period
    granularity: Granularity | None = None
    """Bucket results by this grain; None = one total over the period."""


class SortDirection(StrEnum):
    ASC = "asc"
    DESC = "desc"


class OrderBy(CoreModel):
    member: Member
    direction: SortDirection = SortDirection.DESC


def _duplicates(items: tuple[str, ...]) -> list[str]:
    return sorted({item for item in items if items.count(item) > 1})


class QueryIR(CoreModel):
    version: Literal[1] = 1
    metrics: tuple[Member, ...] = ()
    dimensions: tuple[Member, ...] = ()
    filters: tuple[Filter, ...] = ()
    time: TimeWindow | None = None
    order_by: tuple[OrderBy, ...] = ()
    limit: PositiveInt | None = None

    @model_validator(mode="after")
    def _well_formed(self) -> Self:
        if not self.metrics and not self.dimensions:
            raise ValueError("select at least one metric or dimension")
        for name, items in (("metrics", self.metrics), ("dimensions", self.dimensions)):
            if dupes := _duplicates(items):
                raise ValueError(f"duplicate {name}: {', '.join(dupes)}")
        if both := sorted(set(self.metrics) & set(self.dimensions)):
            raise ValueError(f"members used as both metric and dimension: {', '.join(both)}")
        if self.time is not None and self.time.dimension in self.dimensions:
            raise ValueError("the time dimension goes in `time` (with a granularity), not in both")
        selected = self.selected()
        if unselected := sorted({o.member for o in self.order_by} - selected):
            raise ValueError(f"order_by members must be selected: {', '.join(unselected)}")
        return self

    def selected(self) -> frozenset[str]:
        """Members that appear as output columns."""
        time = {self.time.dimension} if self.time is not None else set()
        return frozenset({*self.metrics, *self.dimensions, *time})

    def members(self) -> frozenset[str]:
        """Every member the IR references, for checking against the semantic store."""
        return self.selected() | {f.member for f in self.filters}
