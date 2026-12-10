"""Planner (P3.5): a validated QueryIR to a ``QueryPlan`` a compiler can translate without
knowing the semantic model or the date. It resolves the IR's member types and domains, the
source and its dialect, the time window's dates (in ``QUERY_TIMEZONE``, counting back from
today), and the row limits: the IR's own limit, or ``QUERY_MAX_ROWS`` fetched one row over so
a cut is visible."""

from collections.abc import Mapping
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from harness.core import (
    AbsoluteRange,
    Clock,
    Dimension,
    Granularity,
    HarnessError,
    Metric,
    PlannedMember,
    QueryIR,
    QueryPlan,
    RelativeRange,
    ResolvedWindow,
    SemanticModel,
)
from harness.query.joins import bridge, bridge_paths, reach


class PlanError(HarnessError):
    """The IR can't be planned: a member the model doesn't have, several sources, or a
    source that isn't configured. ``validate_ir`` catches these first; this is the guard."""


def _months_back(day: date, months: int) -> date:
    """The first of the month ``months`` before ``day``'s month."""
    index = day.year * 12 + (day.month - 1) - months
    return date(index // 12, index % 12 + 1, 1)


def period_start(today: date, unit: Granularity) -> date:
    """The first day of the ``unit`` that contains ``today`` (weeks start on Monday)."""
    match unit:
        case Granularity.DAY:
            return today
        case Granularity.WEEK:
            return today - timedelta(days=today.weekday())
        case Granularity.MONTH:
            return today.replace(day=1)
        case Granularity.QUARTER:
            return date(today.year, (today.month - 1) // 3 * 3 + 1, 1)
        case Granularity.YEAR:
            return date(today.year, 1, 1)


def next_period(start: date, unit: Granularity) -> date:
    """The first day of the ``unit`` after the one starting at ``start``."""
    match unit:
        case Granularity.DAY:
            return start + timedelta(days=1)
        case Granularity.WEEK:
            return start + timedelta(days=7)
        case Granularity.MONTH:
            return _months_back(start, -1)
        case Granularity.QUARTER:
            return _months_back(start, -3)
        case Granularity.YEAR:
            return date(start.year + 1, 1, 1)


def periods(start: date, end: date, unit: Granularity) -> list[date]:
    """The start of every ``unit`` from ``start``'s to ``end``'s, in order."""
    found, at = [], period_start(start, unit)
    while at <= end:
        found.append(at)
        at = next_period(at, unit)
    return found


def period_end(start: date, unit: Granularity) -> date:
    """The last day of the ``unit`` starting at ``start``."""
    return next_period(start, unit) - timedelta(days=1)


def _step_back(start: date, unit: Granularity, count: int) -> date:
    match unit:
        case Granularity.DAY:
            return start - timedelta(days=count)
        case Granularity.WEEK:
            return start - timedelta(weeks=count)
        case Granularity.MONTH:
            return _months_back(start, count)
        case Granularity.QUARTER:
            return _months_back(start, 3 * count)
        case Granularity.YEAR:
            return date(start.year - count, 1, 1)


def resolve_period(period: AbsoluteRange | RelativeRange, today: date) -> tuple[date, date]:
    """Inclusive dates. ``count`` whole units before the current one, or, with
    ``include_current``, the current one so far and ``count - 1`` before it."""
    if isinstance(period, AbsoluteRange):
        return period.start, period.end
    current = period_start(today, period.unit)
    if period.include_current:
        return _step_back(current, period.unit, period.count - 1), today
    return _step_back(current, period.unit, period.count), current - timedelta(days=1)


class Planner:
    def __init__(
        self,
        source_engines: Mapping[str, str],
        clock: Clock,
        *,
        max_rows: int,
        timezone: str,
    ) -> None:
        """``source_engines``: each configured source id and its adapter (its dialect)."""
        self._engines = dict(source_engines)
        self._clock = clock
        self._max_rows = max_rows
        self._zone = ZoneInfo(timezone)
        self._timezone = timezone

    def today(self) -> date:
        return self._clock.now().astimezone(self._zone).date()

    def plan(self, ir: QueryIR, model: SemanticModel) -> QueryPlan:
        members: dict[str, PlannedMember] = {}
        sources: set[str] = set()
        for ref in sorted(ir.members()):
            entity = model.entity(ref.split(".", 1)[0])
            member = model.resolve(ref)
            if entity is None or not isinstance(member, Dimension | Metric):
                raise PlanError(f"{ref} is not a member of the semantic model")
            sources.add(entity.source)
            if isinstance(member, Dimension):
                members[ref] = PlannedMember(
                    ref=ref, kind="dimension", type=member.type, domain=entity.domain
                )
            else:
                members[ref] = PlannedMember(
                    ref=ref,
                    kind="metric",
                    domain=entity.domain,
                    aggregation=member.aggregation,
                    format=member.format,
                )
        if len(sources) != 1:
            raise PlanError(f"a query reads one source; this one reads {sorted(sources)}")
        (source,) = sources
        if source not in self._engines:
            raise PlanError(f"source {source} is not configured")
        today = self.today()
        window = None
        if ir.time is not None:
            start, end = resolve_period(ir.time.period, today)
            window = ResolvedWindow(
                dimension=ir.time.dimension,
                start=start,
                end=end,
                granularity=ir.time.granularity,
            )
        limit = min(ir.limit, self._max_rows) if ir.limit is not None else self._max_rows
        owners = {ref.split(".", 1)[0] for ref in ir.members()}
        joined = bool(set(ir.members()) - set(ir.metrics))  # metrics alone: separate totals
        asked_from = bridge(model, owners) if joined else None
        grouped = {ref.split(".", 1)[0] for ref in ir.dimensions}
        # a metric repeats across groups when a grouping entity isn't one it reaches (an
        # order's FC comes from its shipments, of which it can have several)
        repeated = tuple(
            sorted(
                e
                for e in {m.split(".", 1)[0] for m in ir.metrics}
                if not grouped <= reach(model, e)
            )
        )
        return QueryPlan(
            ir=ir,
            source_id=source,
            source_engine=self._engines[source],
            members=members,
            window=window,
            limit=limit,
            fetch_limit=limit if ir.limit is not None else limit + 1,
            timezone=self._timezone,
            today=today,
            bridge=asked_from,
            join_paths=bridge_paths(model, asked_from, owners) if asked_from else (),
            repeated=repeated,
        )
