"""A forecast run built by the real pipeline over a fake warehouse (P8.8): weekly revenue for
Karnataka (Bengaluru, Mysuru) and Telangana (Hyderabad), 30 weeks of it, through the shipped
``weekly-revenue`` spec. Shared by the forecast service and API tests."""

import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from harness.core import FakeClock, QueryIR, QueryResult, ResultColumn, SemanticModel
from harness.forecast import (
    Backtester,
    Ets,
    ForecastPipeline,
    ForecastRun,
    ModelSet,
    Publisher,
    Reconciler,
    SeasonalNaive,
    SeriesBuilder,
    load_series,
)

REPO: Final = Path(__file__).resolve().parents[1]
TODAY: Final = date(2026, 12, 7)  # a Monday: the last complete week starts 30 November
NOW: Final = datetime(2026, 12, 7, 4, 0, tzinfo=UTC)
STATE, CITY = "customers.state", "customers.city"
TIME = "orders.order_date.week"
WEEKS = 30
CERTIFIED: Final = ("orders.revenue", "orders.order_count")


def _weeks() -> list[date]:
    last = TODAY - timedelta(days=TODAY.weekday() + 7)
    return [last - timedelta(weeks=WEEKS - 1 - i) for i in range(WEEKS)]


def facts() -> list[tuple[str, str, date, float]]:
    rng = random.Random(11)  # noqa: S311 - test data
    rows = []
    for i, week in enumerate(_weeks()):
        rows.append(("KA", "Bengaluru", week, 60000 + 400 * i + rng.gauss(0, 2500)))
        rows.append(("KA", "Mysuru", week, 15000 + rng.gauss(0, 1500)))
        rows.append(("TS", "Hyderabad", week, 30000 + 150 * i + rng.gauss(0, 2000)))
    return rows


@dataclass(frozen=True)
class Rows:
    keys: Sequence[str]
    result: QueryResult


class Warehouse:
    """Answers each level's weekly query by summing ``facts()``, as Cube would."""

    def __init__(self) -> None:
        self.facts = facts()

    async def run(self, ir: QueryIR) -> Rows:
        level = len(ir.dimensions)
        sums: dict[tuple[Any, ...], float] = defaultdict(float)
        for state, city, week, value in self.facts:
            sums[(*(state, city)[:level], week)] += value
        keys = [*ir.dimensions, TIME, ir.metrics[0]]
        rows = tuple((*k[:-1], f"{k[-1].isoformat()}T00:00:00.000", v) for k, v in sums.items())
        columns = tuple(ResultColumn(name=k, native_type="number") for k in keys)
        return Rows(keys, QueryResult(columns=columns, rows=rows, truncated=False, elapsed_ms=1))


def certified(model: SemanticModel, refs: Sequence[str] = CERTIFIED) -> SemanticModel:
    entities = tuple(
        e.model_copy(
            update={
                "metrics": tuple(
                    m.model_copy(update={"certified": f"{e.name}.{m.name}" in refs})
                    for m in e.metrics
                )
            }
        )
        for e in model.entities
    )
    return model.model_copy(update={"entities": entities})


def pipeline() -> ForecastPipeline:
    version, specs = load_series(REPO / "forecast" / "series.yaml")
    builder = SeriesBuilder(
        specs,
        version,
        Warehouse(),
        today=lambda: TODAY,
        max_rows=10000,
        max_series=500,
        tolerance=0.001,
    )
    backtester = Backtester(
        ModelSet((SeasonalNaive(), Ets()), levels=(80, 95), simulations=40, seed=5),
        folds=3,
        min_train=12,
        horizon_days=28,
    )
    publisher = Publisher(Reconciler("wls_var"), FakeClock(NOW), margin=0.05, levels=(80, 95))
    return ForecastPipeline(builder, backtester, publisher)


async def weekly_revenue(model: SemanticModel) -> ForecastRun:
    p = pipeline()
    return await p.run_full(p.builder.spec("weekly-revenue"), certified(model))
