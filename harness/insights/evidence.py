"""Independent re-validation of evidence (P7.6): before a finding is trusted (Laya's verdict,
P7.7; a digest, P7.9), its evidence is re-run from scratch and must give the number it
claims.

**Independent** means nothing the detector computed is reused: each piece of evidence's
query is planned, compiled, checked by the SQL validator and executed again (as the sweep's
principal, through the same ``QueryRunner`` port), and ``observed`` is recomputed from the
fresh rows by the evidence's own ``Measure``:

- ``value``: the metric in the one row (a sum or count with no rows is 0);
- ``ratio``: ``metric / per`` in the one row;
- ``per_sample``: the metric / ``sample_size`` (a cohort's activity per member);
- ``pairs``: baskets holding both items;
- ``share_trend``: one value's share of the metric per period (zero-filled), at the last
  period of a Theil-Sen line through the shares.

Evidence from before P7.6 has no measure: a query with one metric and no dimensions is read
as ``value``; anything else is ``unverifiable``. A relative period is resolved against the
evidence's ``as_of`` date, so the dates are the ones the detector saw.

**Verdicts**, per piece and for the finding (the worst wins: failed, mismatch, unverifiable,
verified): ``verified`` when the recomputed number is within ``tolerance`` (relative) of
``observed``; ``mismatch`` when it isn't: the evidence was tampered with, or the data changed
since; ``unverifiable`` when the evidence can't be recomputed as it says (more rows than the
measure takes, a zero sample); ``failed`` when the query didn't run (the source down, the
validator refusing it). The result is kept on the finding and audited
(``insights.finding.validated``).
"""

from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

from harness.core import (
    AbsoluteRange,
    Clock,
    Evidence,
    EvidenceCheck,
    Finding,
    HarnessError,
    Measure,
    MeasureKind,
    QueryIR,
    RelativeRange,
    Validation,
    ValidationStatus,
)
from harness.insights.anomaly import _bucket, periods, theil_sen
from harness.insights.rules import QueryRunner, RuleRows
from harness.insights.service import InsightsService
from harness.query import resolve_period

_WORST: tuple[ValidationStatus, ...] = ("failed", "mismatch", "unverifiable", "verified")


class UnverifiableError(Exception):
    """The evidence can't be recomputed the way its measure says."""


def _rows(rows: RuleRows) -> list[dict[str, Any]]:
    return [dict(zip(rows.keys, values, strict=True)) for values in rows.result.rows]


def _number(value: Any) -> float:
    return 0.0 if value is None else float(value)


def _one(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if len(rows) > 1:
        raise UnverifiableError(f"the query returns {len(rows)} rows; this measure reads one")
    return rows[0] if rows else {}


def measure_of(evidence: Evidence) -> Measure:
    """The evidence's measure, or the one its query implies (evidence from before P7.6)."""
    if evidence.measure is not None:
        return evidence.measure
    ir = evidence.ir
    if len(ir.metrics) == 1 and not ir.dimensions:
        return Measure(kind=MeasureKind.VALUE, metric=ir.metrics[0])
    raise UnverifiableError("the evidence doesn't say how its number comes from its query")


def pinned(ir: QueryIR, on: date) -> QueryIR:
    """``ir`` with a relative period resolved against ``on``."""
    if ir.time is None or not isinstance(ir.time.period, RelativeRange):
        return ir
    start, end = resolve_period(ir.time.period, on)
    period = AbsoluteRange(start=start, end=end)
    return ir.model_copy(update={"time": ir.time.model_copy(update={"period": period})})


def recompute(evidence: Evidence, ir: QueryIR, rows: RuleRows) -> float:
    """``observed`` from fresh ``rows`` of ``ir``, as the evidence's measure says."""
    measure = measure_of(evidence)
    found = _rows(rows)
    match measure.kind:
        case MeasureKind.VALUE:
            return _number(_one(found).get(measure.metric))
        case MeasureKind.RATIO:
            row = _one(found)
            per = _number(row.get(measure.per or ""))
            if per == 0:
                raise UnverifiableError(f"{measure.per} is now 0, so the ratio has no value")
            return _number(row.get(measure.metric)) / per
        case MeasureKind.PER_SAMPLE:
            if evidence.sample_size == 0:
                raise UnverifiableError("the evidence's sample is 0")
            return _number(_one(found).get(measure.metric)) / evidence.sample_size
        case MeasureKind.PAIRS:
            return float(_pairs(measure, found))
        case MeasureKind.SHARE_TREND:
            return _share_trend(measure, ir, found)


def _pairs(measure: Measure, rows: list[dict[str, Any]]) -> int:
    held: dict[Any, set[Any]] = {}
    for row in rows:
        basket = row.get(measure.basket or "")
        if basket is not None:
            held.setdefault(basket, set()).add(row.get(measure.dimension or ""))
    wanted = set(measure.items)
    return sum(wanted <= items for items in held.values())


def _share_trend(measure: Measure, ir: QueryIR, rows: list[dict[str, Any]]) -> float:
    time = ir.time
    if time is None or time.granularity is None or not isinstance(time.period, AbsoluteRange):
        raise UnverifiableError("a share trend needs a granular query over fixed dates")
    starts = periods(time.period.start, time.period.end, time.granularity)
    at = {s: i for i, s in enumerate(starts)}
    key = f"{time.dimension}.{time.granularity.value}"
    totals, mine = [0.0] * len(starts), [0.0] * len(starts)
    (value,) = measure.items
    for row in rows:
        i = at.get(_bucket(row.get(key)))  # type: ignore[arg-type]
        if i is None:
            continue
        amount = _number(row.get(measure.metric))
        totals[i] += amount
        if row.get(measure.dimension or "") == value:
            mine[i] += amount
    live = [i for i, t in enumerate(totals) if t > 0]
    if len(live) < 2:
        raise UnverifiableError("fewer than two periods have data")
    slope, intercept = theil_sen([float(i) for i in live], [mine[i] / totals[i] for i in live])
    return intercept + slope * live[-1]


def worst(statuses: Sequence[ValidationStatus]) -> ValidationStatus:
    return min(statuses, key=_WORST.index)


class EvidenceValidator:
    def __init__(
        self,
        runner: QueryRunner,
        insights: InsightsService,
        clock: Clock,
        *,
        tolerance: float,
    ) -> None:
        """``tolerance``: the relative difference still counted as the same number."""
        self._runner = runner
        self._insights = insights
        self._clock = clock
        self._tolerance = tolerance

    def same(self, a: float, b: float) -> bool:
        return abs(a - b) <= self._tolerance * max(abs(a), abs(b)) + 1e-9

    async def check(self, finding: Finding) -> Validation:
        """Re-run every piece of ``finding``'s evidence; nothing is stored."""
        checks = [await self._check_one(i, e) for i, e in enumerate(finding.evidence)]
        return Validation(
            status=worst([c.status for c in checks]),
            checks=tuple(checks),
            checked_at=self._clock.now(),
            tolerance=self._tolerance,
        )

    async def validate(self, finding_id: UUID) -> Finding:
        """Check the finding's evidence and keep the result on it (audited)."""
        finding = await self._insights.get(finding_id)
        return await self._insights.record_validation(finding_id, await self.check(finding))

    async def _check_one(self, index: int, evidence: Evidence) -> EvidenceCheck:
        def result(
            status: ValidationStatus, message: str, again: float | None = None
        ) -> EvidenceCheck:
            return EvidenceCheck(
                index=index,
                status=status,
                observed=evidence.observed,
                recomputed=again,
                message=message,
            )

        try:
            measure_of(evidence)
        except UnverifiableError as exc:
            return result("unverifiable", str(exc))
        ir = pinned(evidence.ir, evidence.as_of.date())
        try:
            rows = await self._runner.run(ir)
        except HarnessError as exc:
            return result("failed", str(exc))
        if rows.result.truncated:
            return result("unverifiable", "the re-run was cut at the row cap")
        try:
            again = recompute(evidence, ir, rows)
        except UnverifiableError as exc:
            return result("unverifiable", str(exc))
        if self.same(again, evidence.observed):
            return result("verified", "", again)
        drift = (again - evidence.observed) / abs(evidence.observed) if evidence.observed else None
        by = f" ({drift:+.2%})" if drift is not None else ""
        return result(
            "mismatch",
            f"re-running gives {again:,.6g}, the finding says {evidence.observed:,.6g}{by}",
            again,
        )
