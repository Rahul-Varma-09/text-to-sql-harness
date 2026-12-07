"""The forecast service (P8.8): runs the pipeline and keeps every run in the ``ForecastStore``,
so the explorer, scenarios, explanations and chat read the latest run without building it
again.

**A run** is stored whole: what was built (the history), selected (the backtests) and
published. Each spec's latest run is what everyone sees; older runs stay for comparing a
forecast with what happened.

**Chat.** ``for_query`` matches a chat question's QueryIR to a published series: the same
single metric, over the spec's time dimension at its grain, with no breakdown, filtered only by
equality on the hierarchy's dimensions from the top (``city = Bengaluru`` alone, without the
state, doesn't name a series) plus the spec's own filters. A match returns that series'
published forecast as a chat block; anything else returns nothing, and the answer stands as
it is.
"""

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field

from harness.core import (
    CoreModel,
    FilterOp,
    ForecastStore,
    ForecastSummary,
    Granularity,
    Metric,
    NotFoundError,
    QueryIR,
    Scalar,
    SemanticModel,
    StoredForecast,
)
from harness.forecast.explain import ForecastExplainer, ForecastExplanation
from harness.forecast.models import Interval
from harness.forecast.publish import ForecastPipeline, ForecastRun
from harness.forecast.scenario import Scenario, ScenarioResult, ScenarioRunner
from harness.forecast.series import NodeKey, SeriesSpec


class CatalogEntry(CoreModel):
    spec_id: str
    title: str
    domain: str
    metric: str
    granularity: Granularity
    hierarchy: tuple[str, ...]
    published: ForecastSummary | None = None
    """The latest run; None: never published."""
    status: str = "not_published"
    series: int = 0
    flagged: int = 0
    notes: tuple[str, ...] = ()


class ForecastBlock(CoreModel):
    """A published series' forecast, as chat shows it under an answer."""

    spec_id: str
    title: str
    metric: str
    format: Literal["number", "currency", "percent"] = "number"
    """How the metric's values are written (the semantic model's format)."""
    granularity: Granularity
    version: str
    published_at: AwareDatetime
    segment: dict[str, Scalar | None] = Field(default_factory=dict)
    label: str
    periods: tuple[date, ...]
    point: tuple[float, ...]
    intervals: tuple[Interval, ...] = ()
    model: str
    label_model: str = ""
    fallback: bool
    reason: str = ""
    mase: float | None = None
    baseline_mase: float | None = None
    rmse: float | None = None
    folds: int = 0


def match_series(spec: SeriesSpec, ir: QueryIR) -> NodeKey | None:
    """The node of ``spec`` that ``ir`` asks about over time, or None."""
    time = ir.time
    if (
        ir.metrics != (spec.metric,)
        or ir.dimensions
        or time is None
        or time.dimension != spec.time
        or time.granularity != spec.granularity
    ):
        return None
    filters = [f for f in ir.filters if f not in spec.filters]
    if any(f not in ir.filters for f in spec.filters):
        return None
    segment: dict[str, Scalar] = {}
    for f in filters:
        if f.op is not FilterOp.EQUALS or f.member not in spec.hierarchy or f.member in segment:
            return None
        segment[f.member] = f.values[0]
    depth = len(segment)
    if set(segment) != set(spec.hierarchy[:depth]):
        return None
    return tuple((d, segment[d]) for d in spec.hierarchy[:depth])


class ForecastService:
    def __init__(
        self,
        pipeline: ForecastPipeline,
        store: ForecastStore,
        scenarios: ScenarioRunner,
        explainer: ForecastExplainer,
        model: Callable[[], Awaitable[SemanticModel]],
    ) -> None:
        self.pipeline = pipeline
        self.store = store
        self.scenarios = scenarios
        self.explainer = explainer
        self._model = model
        self._loaded: dict[str, tuple[UUID, ForecastRun]] = {}

    @property
    def specs(self) -> tuple[SeriesSpec, ...]:
        return self.pipeline.builder.specs

    def spec(self, spec_id: str) -> SeriesSpec:
        found = next((s for s in self.specs if s.id == spec_id), None)
        if found is None:
            raise NotFoundError(f"no forecast series {spec_id!r}")
        return found

    # -------------------------------------------------------------- running

    async def run(self) -> list[ForecastRun]:
        """Every spec built, backtested, published and stored."""
        model = await self._model()
        return [await self.run_one(spec.id, model) for spec in self.specs]

    async def run_one(self, spec_id: str, model: SemanticModel | None = None) -> ForecastRun:
        spec = self.spec(spec_id)
        run = await self.pipeline.run_full(spec, model or await self._model())
        run_id = uuid4()
        await self.store.save(
            StoredForecast(
                run_id=run_id,
                spec_id=spec.id,
                version=run.published.version,
                published_at=run.published.published_at,
                document=run.model_dump(mode="json"),
            )
        )
        self._loaded[spec.id] = (run_id, run)
        return run

    # -------------------------------------------------------------- reading

    async def latest(self, spec_id: str) -> ForecastRun | None:
        """The latest stored run of ``spec_id``; None when never published."""
        self.spec(spec_id)
        newest = await self.store.history(spec_id, limit=1)
        if not newest:
            return None
        kept = self._loaded.get(spec_id)
        if kept is not None and kept[0] == newest[0].run_id:
            return kept[1]
        stored = await self.store.latest(spec_id)
        if stored is None:
            return None
        run = ForecastRun.model_validate(stored.document)
        self._loaded[spec_id] = (stored.run_id, run)
        return run

    async def require(self, spec_id: str) -> ForecastRun:
        run = await self.latest(spec_id)
        if run is None:
            raise NotFoundError(f"{spec_id} hasn't been published yet")
        return run

    async def catalog(self) -> list[CatalogEntry]:
        published = {s.spec_id: s for s in await self.store.summaries()}
        entries = []
        for spec in self.specs:
            head: dict[str, Any] = {
                "spec_id": spec.id,
                "title": spec.title,
                "domain": spec.domain,
                "metric": spec.metric,
                "granularity": spec.granularity,
                "hierarchy": spec.hierarchy,
            }
            summary = published.get(spec.id)
            run = await self.latest(spec.id) if summary is not None else None
            if summary is None or run is None:
                entries.append(CatalogEntry(**head))
                continue
            p = run.published
            entries.append(
                CatalogEntry(
                    **head,
                    published=summary,
                    status=p.status,
                    series=sum(1 for n in p.nodes if n.model != "none"),
                    flagged=len(p.flagged),
                    notes=p.notes,
                )
            )
        return entries

    # -------------------------------------------------------------- using

    async def scenario(self, spec_id: str, scenario: Scenario) -> ScenarioResult:
        return self.scenarios.run(await self.require(spec_id), scenario)

    async def explain(self, spec_id: str, key: NodeKey) -> ForecastExplanation:
        run = await self.require(spec_id)
        return await self.explainer.explain_run(run, key, model=await self._model())

    async def for_query(self, ir: QueryIR) -> ForecastBlock | None:
        """The published forecast a chat question's IR asks about over time, if any."""
        for spec in self.specs:
            key = match_series(spec, ir)
            if key is None:
                continue
            run = await self.latest(spec.id)
            node = run.published.node(key) if run is not None else None
            if run is None or node is None or node.model == "none" or not node.point:
                return None
            p = run.published
            metric = (await self._model()).resolve(p.metric)
            return ForecastBlock(
                spec_id=spec.id,
                title=p.title,
                metric=p.metric,
                format=metric.format if isinstance(metric, Metric) else "number",
                granularity=p.granularity,
                version=p.version,
                published_at=p.published_at,
                segment=dict(key),
                label=node.label,
                periods=p.periods,
                point=node.point,
                intervals=node.intervals,
                model=node.model,
                label_model=node.label_model,
                fallback=node.fallback,
                reason=node.reason,
                mase=node.mase,
                baseline_mase=node.baseline_mase,
                rmse=node.rmse,
                folds=node.folds,
            )
        return None
