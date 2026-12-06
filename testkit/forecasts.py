"""Published forecasts to explain (P8.7), shaped like the seed warehouse's: weekly revenue's
total published by ETS, and a city that publishes the flagged baseline. Shared by the
explainer's unit tests and its replay test."""

from datetime import UTC, date, datetime, timedelta
from typing import Final

from harness.core import Granularity
from harness.forecast import Interval, PublishedForecast, PublishedNode

NOW: Final = datetime(2026, 12, 7, 4, 0, tzinfo=UTC)
FIRST: Final = date(2026, 12, 7)
PERIODS: Final = tuple(FIRST + timedelta(weeks=i) for i in range(13))
CITY: Final = (("customers.state", "state_3"), ("customers.city", "city_12"))

_TOTAL_POINT = (
    97995.0,
    99120.5,
    98410.25,
    100230.0,
    99875.75,
    101020.0,
    100560.5,
    102340.0,
    101905.25,
    103110.0,
    102780.5,
    104015.0,
    103650.75,
)
_CITY_POINT = (3120.0,) * 13


def _band(point: tuple[float, ...], level: int, start: float, growth: float) -> Interval:
    half = [start + growth * h for h in range(len(point))]
    return Interval(
        level=level,
        lower=tuple(max(0.0, round(p - w, 2)) for p, w in zip(point, half, strict=True)),
        upper=tuple(round(p + w, 2) for p, w in zip(point, half, strict=True)),
    )


TOTAL: Final = PublishedNode(
    key=(),
    level=0,
    label="overall",
    model="ets",
    label_model="ETS(A,N,N)",
    fallback=False,
    point=_TOTAL_POINT,
    intervals=(_band(_TOTAL_POINT, 80, 74417.0, 1500.0), _band(_TOTAL_POINT, 95, 113900.0, 2300.0)),
    mase=0.8657,
    baseline_mase=1.0602,
    rmse=56012.4,
    coverage={80: 0.87, 95: 0.94},
    folds=4,
    widen=1.04,
    intervals_from="widened",
    adjustment=0.0714,
)

CITY_NODE: Final = PublishedNode(
    key=CITY,
    level=2,
    label="state state_3, city city_12",
    model="seasonal_naive",
    label_model="naive",
    fallback=True,
    reason="no model beat the baseline in backtests",
    point=_CITY_POINT,
    intervals=(_band(_CITY_POINT, 80, 2900.0, 0.0), _band(_CITY_POINT, 95, 3120.0, 0.0)),
    mase=1.0,
    baseline_mase=1.0,
    rmse=2264.8,
    folds=4,
    adjustment=0.35,
)

WEEKLY_REVENUE: Final = PublishedForecast(
    spec_id="weekly-revenue",
    title="Weekly revenue",
    domain="sales",
    metric="orders.revenue",
    version="weekly-revenue@v1@test",
    granularity=Granularity.WEEK,
    status="ok",
    published_at=NOW,
    periods=PERIODS,
    levels=(80, 95),
    reconcile_method="wls_var",
    nodes=(TOTAL, CITY_NODE),
)

RECENT_TOTAL: Final = (
    96210.0,
    101450.0,
    88730.0,
    112960.0,
    93115.0,
    105880.0,
    99020.0,
    90455.0,
    108300.0,
    97640.0,
    101210.0,
    94875.0,
    100010.0,
)
"""The total's actual last 13 weeks."""

CASES: Final = {"total": ((), RECENT_TOTAL), "city": (CITY, None)}
"""Replay cases: (node key, recent actuals)."""
