"""Forecasts at ROUTE_FORECASTS (P8.8): what is forecast and when it was last published, a
published forecast with its history for the explorer, scenarios, explanations, and a run on
demand.

Everyone signed in reads forecasts and asks for explanations. Scenarios are for the people
who plan with them: analysts, Domain Heads and admins. Running the forecasts now (rather than
waiting for FORECAST_SCHEDULE_CRON) is for admins.
"""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.container import Container
from app.dependencies import CurrentPrincipal, get_container, require_roles
from harness.core import Granularity, Metric, Principal, Role, Scalar
from harness.forecast import (
    CatalogEntry,
    ForecastExplanation,
    ForecastRun,
    Interval,
    NodeKey,
    Scenario,
    ScenarioError,
    SeriesSpec,
)

router = APIRouter(tags=["forecasts"])
Deps = Annotated[Container, Depends(get_container)]
PLANNERS = (Role.ANALYST, Role.DOMAIN_HEAD, Role.ADMIN)
Planner = Annotated[Principal, Depends(require_roles(*PLANNERS))]
Admin = Annotated[Principal, Depends(require_roles(Role.ADMIN))]


def _plans(me: Principal) -> bool:
    return any(me.has_role(r) for r in PLANNERS)


# ------------------------------------------------------------------ views


class CatalogView(BaseModel):
    items: list[CatalogEntry]
    can_run: bool
    can_scenario: bool


class SeriesView(BaseModel):
    segment: dict[str, Scalar | None]
    """The series: hierarchy dimension -> value, from the top ({} is the total)."""
    label: str
    level: int
    model: str
    label_model: str
    fallback: bool
    reason: str
    history: list[float | None]
    """One value per history period (None: before its first data, or unknown)."""
    point: list[float]
    intervals: list[Interval]
    mase: float | None
    baseline_mase: float | None
    rmse: float | None
    coverage: dict[int, float]
    folds: int
    widen: float
    intervals_from: str
    adjustment: float


class ForecastView(BaseModel):
    spec_id: str
    title: str
    domain: str
    metric: str
    format: Literal["number", "currency", "percent"]
    granularity: Granularity
    hierarchy: list[str]
    version: str
    status: str
    published_at: AwareDatetime
    levels: list[int]
    reconcile_method: str
    history_periods: list[date]
    periods: list[date]
    series: list[SeriesView]
    notes: list[str]
    can_scenario: bool


class ScenarioSeries(BaseModel):
    segment: dict[str, Scalar | None]
    label: str
    model: str
    point: list[float]
    intervals: list[Interval]
    delta: list[float]
    total_delta: float
    change: float | None


class ScenarioView(BaseModel):
    name: str
    periods: list[date]
    series: list[ScenarioSeries]
    moved: int
    notes: list[str]


class ExplainBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segment: dict[str, Scalar | None] = Field(default_factory=dict)


# ------------------------------------------------------------------ helpers


def _segment(key: NodeKey) -> dict[str, Scalar | None]:
    return dict(key)


def _key(spec: SeriesSpec, segment: dict[str, Scalar | None]) -> NodeKey:
    depth = len(segment)
    if set(segment) != set(spec.hierarchy[:depth]):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "a segment names the hierarchy from the top: " + ", ".join(spec.hierarchy),
        )
    return tuple((d, segment[d]) for d in spec.hierarchy[:depth])


async def _view(run: ForecastRun, container: Container, me: Principal) -> ForecastView:
    p = run.published
    model = await container.semantic.model()
    metric = model.resolve(p.metric)
    history = {n.key: n.values for n in run.built.nodes}
    return ForecastView(
        spec_id=p.spec_id,
        title=p.title,
        domain=p.domain,
        metric=p.metric,
        format=metric.format if isinstance(metric, Metric) else "number",
        granularity=p.granularity,
        hierarchy=list(run.spec.hierarchy),
        version=p.version,
        status=p.status,
        published_at=p.published_at,
        levels=list(p.levels),
        reconcile_method=p.reconcile_method,
        history_periods=list(run.built.periods),
        periods=list(p.periods),
        series=[
            SeriesView(
                segment=_segment(n.key),
                label=n.label,
                level=n.level,
                model=n.model,
                label_model=n.label_model,
                fallback=n.fallback,
                reason=n.reason,
                history=list(history.get(n.key, ())),
                point=list(n.point),
                intervals=list(n.intervals),
                mase=n.mase,
                baseline_mase=n.baseline_mase,
                rmse=n.rmse,
                coverage=dict(n.coverage),
                folds=n.folds,
                widen=n.widen,
                intervals_from=n.intervals_from,
                adjustment=n.adjustment,
            )
            for n in p.nodes
            if n.model != "none"
        ],
        notes=list(p.notes),
        can_scenario=_plans(me),
    )


# ------------------------------------------------------------------ routes


@router.get("", response_model=CatalogView)
async def catalog(me: CurrentPrincipal, container: Deps) -> CatalogView:
    return CatalogView(
        items=await container.forecast_service.catalog(),
        can_run=me.has_role(Role.ADMIN),
        can_scenario=_plans(me),
    )


@router.post("/run", response_model=CatalogView)
async def run_now(me: Admin, container: Deps) -> CatalogView:
    """Build, backtest, publish and store every forecast now."""
    await container.forecast_service.run()
    return await catalog(me, container)


@router.get("/{spec_id}", response_model=ForecastView)
async def forecast(spec_id: str, me: CurrentPrincipal, container: Deps) -> ForecastView:
    run = await container.forecast_service.require(spec_id)
    return await _view(run, container, me)


@router.post("/{spec_id}/scenarios", response_model=ScenarioView)
async def scenario(spec_id: str, body: Scenario, _: Planner, container: Deps) -> ScenarioView:
    try:
        result = await container.forecast_service.scenario(spec_id, body)
    except ScenarioError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    deltas = {d.key: d for d in result.deltas}
    return ScenarioView(
        name=body.name,
        periods=list(result.periods),
        series=[
            ScenarioSeries(
                segment=_segment(n.key),
                label=n.label,
                model=n.model,
                point=list(n.point),
                intervals=list(n.intervals),
                delta=list(deltas[n.key].delta),
                total_delta=deltas[n.key].total_delta,
                change=deltas[n.key].change,
            )
            for n in result.published.nodes
            if n.model != "none"
        ],
        moved=len(result.moved),
        notes=list(result.notes),
    )


@router.post("/{spec_id}/explanation", response_model=ForecastExplanation)
async def explanation(
    spec_id: str, body: ExplainBody, _: CurrentPrincipal, container: Deps
) -> ForecastExplanation:
    spec = container.forecast_service.spec(spec_id)
    try:
        return await container.forecast_service.explain(spec_id, _key(spec, body.segment))
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
