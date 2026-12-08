"""Executor (P3.7): runs a validated plan under the user's database role and describes the
result: its summary (the facts an answer states) and the chart that shows it.

Execution goes through the compiler, which runs the plan as the user's own database role
(Cube: one database user per role, so the source's grants and row policies apply to the
user, not to the harness). Only a plan whose compiled statement passed the SQL validator
runs; the compiler generates the same statement for the same plan and user, which the T3
tests check by running both.

L2's model-written SQL (P5.1) has no plan: ``run_sql`` runs the validated statement on the
source adapter itself, as the same user's database role, capped at the row limit. Its rows
are a listing, so its summary states only how many there are and its chart is the table."""

from collections.abc import Mapping

from harness.config import SourceSettings
from harness.core import (
    CompiledQuery,
    CoreModel,
    HarnessError,
    Principal,
    QueryCompiler,
    QueryPlan,
    QueryResult,
    SourceAdapter,
)
from harness.knowledge import SourceAdapterFactory, release
from harness.observability import Tracer
from harness.query.chart import ChartSpec, ChartType, pick_chart
from harness.query.sqlcheck import SqlValidation
from harness.query.summary import Summary, summarise


class NotValidatedError(HarnessError):
    """A plan reached the executor without passing the SQL validator."""


class Execution(CoreModel):
    result: QueryResult
    summary: Summary
    chart: ChartSpec


class SourcePool:
    """One adapter per configured source, opened on first use and kept (ClickHouse holds an
    HTTP session); ``close`` releases them all."""

    def __init__(self, sources: Mapping[str, SourceSettings], factory: SourceAdapterFactory):
        self._sources = dict(sources)
        self._factory = factory
        self._open: dict[str, SourceAdapter] = {}

    def get(self, source_id: str) -> SourceAdapter:
        if source_id not in self._open:
            settings = self._sources.get(source_id)
            if settings is None:
                raise HarnessError(f"source {source_id} is not configured")
            self._open[source_id] = self._factory(source_id, settings)
        return self._open[source_id]

    async def close(self) -> None:
        for adapter in self._open.values():
            await release(adapter)
        self._open.clear()


class Executor:
    def __init__(
        self,
        compiler: QueryCompiler,
        *,
        top_n: int,
        max_bars: int,
        max_series: int,
        label_chars: int,
        tracer: Tracer | None = None,
    ) -> None:
        self._compiler = compiler
        self._top_n = top_n
        self._chart = {"max_bars": max_bars, "max_series": max_series, "label_chars": label_chars}
        self._tracer = tracer or Tracer("query")

    async def run(
        self,
        plan: QueryPlan,
        validation: SqlValidation,
        principal: Principal,
        *,
        session_id: str | None = None,
    ) -> Execution:
        if not validation.ok:
            raise NotValidatedError("the query did not pass the SQL validator")
        with self._tracer.stage(
            "execute", principal=principal, session_id=session_id, source_id=plan.source_id
        ) as span:
            result = await self._compiler.execute(plan, principal)
            span.set_attribute("t2s.result.rows", len(result.rows))
            span.set_attribute("t2s.result.truncated", result.truncated)
            span.set_attribute("t2s.result.elapsed_ms", result.elapsed_ms)
        return self.describe(plan, result, principal=principal, session_id=session_id)

    def describe(
        self,
        plan: QueryPlan,
        result: QueryResult,
        *,
        principal: Principal | None = None,
        session_id: str | None = None,
    ) -> Execution:
        """The summary and chart of a result, run now or taken from the result cache."""
        with self._tracer.stage("summarise", principal=principal, session_id=session_id) as span:
            summary = summarise(plan, result, top_n=self._top_n)
            chart = pick_chart(plan, result, summary, **self._chart)
            span.set_attribute("t2s.chart.type", chart.type.value)
        return Execution(result=result, summary=summary, chart=chart)

    async def run_sql(
        self,
        source: SourceAdapter,
        compiled: CompiledQuery,
        validation: SqlValidation,
        principal: Principal,
        *,
        max_rows: int,
        timeout_s: float,
        session_id: str | None = None,
    ) -> Execution:
        """Run L2's validated statement on ``source`` as ``principal``'s database role."""
        if not validation.ok:
            raise NotValidatedError("the query did not pass the SQL validator")
        with self._tracer.stage(
            "execute", principal=principal, session_id=session_id, source_id=source.source_id
        ) as span:
            result = await source.execute(compiled, principal, max_rows, timeout_s)
            span.set_attribute("t2s.result.rows", len(result.rows))
            span.set_attribute("t2s.result.truncated", result.truncated)
            span.set_attribute("t2s.result.elapsed_ms", result.elapsed_ms)
        return describe_rows(result)


def describe_rows(result: QueryResult) -> Execution:
    """A plan-free result (L2): its row count, shown as a table."""
    return Execution(
        result=result,
        summary=Summary(
            rows=len(result.rows),
            truncated=result.truncated,
            groups=(),
            empty_groups=0,
            metrics=(),
        ),
        chart=ChartSpec(type=ChartType.TABLE, reason="rows from a query written for this question"),
    )
