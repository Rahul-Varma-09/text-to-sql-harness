# ruff: noqa: E501
"""Anomaly detection (P7.3): synthetic series with planted anomalies, then the detector turning
anomalous periods into findings."""

import random
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from harness.core import (
    AbsoluteRange,
    FakeClock,
    FilterOp,
    FindingCategory,
    FindingKind,
    FindingQuery,
    Granularity,
    InMemoryAuditLog,
    InMemoryFindingStore,
    QueryFailedError,
    QueryIR,
    QueryResult,
    ResultColumn,
)
from harness.insights import (
    AnomalyDetector,
    AnomalyError,
    InsightsService,
    Monitor,
    RuleRows,
    confidence,
    detect,
    load_monitors,
    periods,
    score,
    theil_sen,
)
from harness.insights.anomaly import period_label
from harness.query import period_end
from harness.semantic import YamlSemanticStore
from testkit.contracts.findings import HALF_LIFE_H, NOW

REPO = Path(__file__).resolve().parents[3]
TODAY = date(2026, 12, 4)  # a Friday; the current week starts Monday 30 November


def series(
    n: int,
    *,
    seed: int,
    level: float = 1000,
    slope: float = 0,
    season: tuple[float, ...] = (0,),
    noise: float = 20,
) -> list[float | None]:
    """A daily-style series: level + trend + a repeating season + gaussian noise."""
    rng = random.Random(seed)  # noqa: S311 - synthetic test data, not security
    return [level + slope * i + season[i % len(season)] + rng.gauss(0, noise) for i in range(n)]


WEEKLY = (120.0, 80.0, 60.0, 40.0, 90.0, -150.0, -240.0)  # busy weekdays, quiet weekends


def found(values: list[float | None], **kw: Any) -> list[int]:
    options: dict[str, Any] = {
        "season": 1,
        "threshold": 3.5,
        "test_periods": 1,
        "min_history": 8,
        **kw,
    }
    return [p.index for p in detect(values, **options)]


# ------------------------------------------------------------------ the test


def test_theil_sen_ignores_outliers() -> None:
    xs = [float(i) for i in range(10)]
    ys = [3 + 2 * x for x in xs]
    ys[4] = 500  # one wild point
    slope, intercept = theil_sen(xs, ys)
    assert (slope, intercept) == pytest.approx((2, 3))


@pytest.mark.parametrize("seed", range(5))
def test_a_planted_spike_is_found_against_a_weekly_season(seed: int) -> None:
    values = series(8 * 7, seed=seed, season=WEEKLY)
    clean = values[-1]
    assert clean is not None
    values[-1] = clean + 10 * 20  # ten noise widths up
    point = score(values, len(values) - 1, season=7)
    assert point is not None
    assert point.z > 3.5
    assert point.expected == pytest.approx(clean, abs=60)  # what the season says, near the truth
    assert found(values, season=7) == [len(values) - 1]


@pytest.mark.parametrize("seed", range(5))
def test_a_planted_drop_is_found(seed: int) -> None:
    values = series(60, seed=seed)
    values[-1] = 1000 - 10 * 20
    (point,) = detect(values, season=1, threshold=3.5, test_periods=1, min_history=8)
    assert point.z < -3.5


def test_clean_series_raise_no_alarms() -> None:
    alarms = 0
    for seed in range(40):
        alarms += len(
            found(series(8 * 7, seed=seed, season=WEEKLY, slope=3), season=7, test_periods=3)
        )
    assert alarms <= 1  # 120 tests at |z| >= 3.5: about 0.05 false alarms expected


def test_the_season_matters() -> None:
    values = series(8 * 7 - 1, seed=1, season=WEEKLY)  # ends on the quiet Sunday
    assert found(values, season=7) == []
    assert found(values, season=1) == [len(values) - 1]  # without the season, Sunday looks wrong


def test_steady_growth_is_not_an_anomaly() -> None:
    values = series(40, seed=3, slope=25, noise=10)
    assert found(values) == []
    flat_reading = score(values, 39, season=1)
    assert flat_reading is not None
    assert flat_reading.expected == pytest.approx(1000 + 25 * 39, abs=30)


def test_a_past_outlier_doesnt_hide_the_next_one() -> None:
    values = series(40, seed=4)
    values[20] = 5000  # an old spike
    values[-1] = 1000 + 10 * 20
    assert found(values) == [39]


def test_a_flat_history_tolerates_wobble_but_not_a_jump() -> None:
    flat: list[float | None] = [500.0] * 20
    assert found([*flat, 503.0]) == []  # 0.6%: under the 1% floor's 3.5 widths
    assert found([*flat, 600.0]) == [20]


def test_not_enough_history_is_not_tested() -> None:
    values = series(10, seed=5)
    values[-1] = 9999
    assert found(values, min_history=12) == []
    assert found(values, season=7) == []  # needs two full seasons
    assert found([None, None, 1.0]) == []


def test_missing_points_are_skipped_not_zero() -> None:
    values: list[float | None] = [*series(30, seed=6)]
    values[10] = None
    values[20] = None
    values[-1] = 1000 + 12 * 20
    assert found(values) == [29]


def test_only_the_alerted_direction_is_reported() -> None:
    values = series(30, seed=7)
    values[-1] = 1000 + 10 * 20
    assert found(values, direction="up") == [29]
    assert found(values, direction="down") == []


def test_several_recent_periods_can_be_tested() -> None:
    values = series(40, seed=8)
    values[-3] = 1000 + 10 * 20
    values[-1] = 1000 - 10 * 20
    assert found(values, test_periods=3) == [37, 39]
    assert found(values, test_periods=1) == [39]


@pytest.mark.parametrize(("z", "expected"), [(3.5, 0.5), (-7, 0.75), (35, 0.95), (1e9, 0.99)])
def test_confidence_rises_with_z(z: float, expected: float) -> None:
    assert confidence(z, 3.5) == pytest.approx(expected)


# ------------------------------------------------------------------ periods


def test_periods_and_their_labels() -> None:
    weeks = periods(date(2026, 11, 4), date(2026, 11, 29), Granularity.WEEK)
    assert weeks == [date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16), date(2026, 11, 23)]
    assert period_end(date(2026, 11, 23), Granularity.WEEK) == date(2026, 11, 29)
    months = periods(date(2026, 11, 15), date(2027, 2, 1), Granularity.MONTH)
    assert months == [date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)]
    assert period_end(date(2027, 2, 1), Granularity.MONTH) == date(2027, 2, 28)
    assert periods(date(2026, 2, 1), date(2026, 9, 1), Granularity.QUARTER) == [
        date(2026, 1, 1),
        date(2026, 4, 1),
        date(2026, 7, 1),
    ]
    assert period_label(date(2026, 11, 23), Granularity.WEEK) == "the week of 2026-11-23"
    assert period_label(date(2026, 11, 1), Granularity.MONTH) == "November 2026"
    assert period_label(date(2026, 10, 1), Granularity.QUARTER) == "Q4 2026"


# ------------------------------------------------------------------ monitors


MONITOR: dict[str, Any] = {
    "id": "weekly-revenue",
    "title": "Weekly revenue",
    "domain": "sales",
    "metric": "orders.revenue",
    "time": "orders.order_date",
    "granularity": "week",
    "lookback": 26,
    "good": "up",
    "impact": {"basis": "Revenue off the trend."},
}


def test_a_monitor_needs_enough_lookback() -> None:
    with pytest.raises(ValueError, match="lookback is too short"):
        Monitor.model_validate({**MONITOR, "lookback": 8})
    with pytest.raises(ValueError, match="lookback is too short"):
        Monitor.model_validate({**MONITOR, "season": 7, "lookback": 14})


def test_loading_monitors(tmp_path: Path) -> None:
    path = tmp_path / "monitors.yaml"
    path.write_text(
        "version: 2\nmonitors:\n  - {id: a, title: A, domain: sales, metric: orders.revenue, time: orders.order_date, granularity: week, lookback: 26}\n"
    )
    version, monitors = load_monitors(path)
    assert version.startswith("v2@")
    assert [m.id for m in monitors] == ["a"]
    path.write_text(
        path.read_text()
        + "  - {id: a, title: B, domain: sales, metric: orders.revenue, time: orders.order_date, granularity: week, lookback: 26}\n"
    )
    with pytest.raises(AnomalyError, match="used more than once: a"):
        load_monitors(path)
    path.write_text("version: 1\nmonitors:\n  - {id: a, colour: red}\n")
    with pytest.raises(AnomalyError, match="malformed"):
        load_monitors(path)
    with pytest.raises(AnomalyError, match="can't be read"):
        load_monitors(tmp_path / "missing.yaml")


async def test_the_shipped_monitors_fit_the_seed_model() -> None:
    from harness.insights.anomaly import fit

    _, monitors = load_monitors(REPO / "insights" / "monitors.yaml")
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    assert monitors
    assert {m.id: fit(m, model, max_rows=1000) for m in monitors} == {m.id: [] for m in monitors}


# ------------------------------------------------------------------ the detector


WEEKS = periods(
    date(2026, 6, 1), date(2026, 11, 29), Granularity.WEEK
)  # the 26 weeks before today's


def weekly_rows(
    values: dict[str | None, list[float | None]],
    metric: str = "orders.revenue",
    dim: str | None = None,
) -> RuleRows:
    keys = ([dim] if dim else []) + ["orders.order_date.week", metric]
    data: list[tuple[Any, ...]] = []
    for segment, series_values in values.items():
        for week, value in zip(WEEKS, series_values, strict=True):
            if value is None:
                continue  # no row for an empty week
            data.append(((segment,) if dim else ()) + (f"{week.isoformat()}T00:00:00.000", value))
    columns = tuple(ResultColumn(name=k, native_type="number") for k in keys)
    return RuleRows(
        keys=keys,
        result=QueryResult(columns=columns, rows=tuple(data), truncated=False, elapsed_ms=2),
    )


class Runner:
    def __init__(self, answer: RuleRows | Exception) -> None:
        self.answer = answer
        self.asked: list[QueryIR] = []

    async def run(self, ir: QueryIR) -> RuleRows:
        self.asked.append(ir)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Rig:
    def __init__(self, monitors: list[dict[str, Any]], answer: RuleRows | Exception) -> None:
        self.clock = FakeClock(NOW)
        self.service = InsightsService(
            InMemoryFindingStore(),
            InMemoryAuditLog(),
            self.clock,
            currency="INR",
            half_life_h=HALF_LIFE_H,
        )
        self.runner = Runner(answer)
        self.detector = AnomalyDetector(
            [Monitor.model_validate(m) for m in monitors],
            "v1@abc",
            self.runner,
            self.service,
            self.clock,
            today=lambda: TODAY,
            currency="INR",
            max_rows=1000,
        )

    async def run(self) -> Any:
        model = await YamlSemanticStore(REPO / "semantic" / "model").load()
        return await self.detector.run(model)

    async def findings(self) -> Any:
        return (await self.service.inbox(FindingQuery())).items


def revenue(seed: int, last: float | None = None) -> list[float | None]:
    values = series(26, seed=seed, level=100_000, noise=2_000)
    if last is not None:
        values[-1] = last
    return values


async def test_an_anomalous_week_becomes_a_finding() -> None:
    rig = Rig([MONITOR], weekly_rows({None: revenue(1, last=60_000)}))
    (outcome,) = await rig.run()
    assert (outcome.status, outcome.series, outcome.anomalies) == ("anomalous", 1, 1)
    (asked,) = rig.runner.asked
    assert asked.time is not None
    assert (asked.time.granularity, asked.time.period.count) == (Granularity.WEEK, 26)  # type: ignore[union-attr]
    (f,) = await rig.findings()
    assert (f.kind, f.category, f.domain) == (
        FindingKind.ANOMALY,
        FindingCategory.MISTAKE,
        "sales",
    )  # revenue fell: bad
    assert f.title == "Weekly revenue fell in the week of 2026-11-23"
    assert "overall: 60,000 in the week of 2026-11-23, against" in f.summary
    assert f.key == "weekly-revenue|2026-11-23"
    assert f.detector_version == "weekly-revenue@v1@abc"
    (e,) = f.evidence
    assert e.observed == 60_000
    assert e.expected == pytest.approx(100_000, rel=0.05)
    assert e.ir.time is not None
    assert isinstance(e.ir.time.period, AbsoluteRange)
    assert (e.ir.time.period.start, e.ir.time.period.end, e.ir.time.granularity) == (
        date(2026, 11, 23),
        date(2026, 11, 29),
        None,
    )
    assert f.impact is not None
    assert float(f.impact.amount) == pytest.approx(40_000, rel=0.15)
    assert 0.5 <= f.confidence <= 0.99


async def test_a_jump_where_up_is_good_is_growth() -> None:
    rig = Rig([MONITOR], weekly_rows({None: revenue(2, last=150_000)}))
    await rig.run()
    (f,) = await rig.findings()
    assert (f.category, f.title) == (
        FindingCategory.GROWTH,
        "Weekly revenue jumped in the week of 2026-11-23",
    )


async def test_each_segment_is_its_own_series_and_empty_weeks_count_as_zero() -> None:
    monitor = {
        **MONITOR,
        "id": "orders-by-method",
        "metric": "orders.order_count",
        "dimensions": ["orders.payment_method"],
        "impact": None,
    }
    steady: list[float | None] = [float(40 + (i % 3)) for i in range(26)]
    collapsed: list[float | None] = [*steady[:-1], None]  # no orders at all last week
    rig = Rig(
        [monitor],
        weekly_rows(
            {"upi": steady, "card": collapsed, None: [*steady[:-1], 90.0]},
            metric="orders.order_count",
            dim="orders.payment_method",
        ),
    )
    (outcome,) = await rig.run()
    assert (outcome.series, outcome.anomalies) == (3, 2)
    titles = sorted(f.title for f in await rig.findings())
    assert titles == [
        "Weekly revenue fell in the week of 2026-11-23 (payment method card)",
        "Weekly revenue jumped in the week of 2026-11-23 (payment method not set)",
    ]
    card = next(f for f in await rig.findings() if "card" in f.title)
    assert card.evidence[0].observed == 0  # filled: nothing happened
    assert card.impact is None
    unset = next(f for f in await rig.findings() if "not set" in f.title)
    assert unset.evidence[0].ir.filters[-1].op is FilterOp.IS_NOT_SET
    assert unset.key == "orders-by-method|2026-11-23|orders.payment_method:unset"


async def test_the_same_week_found_again_updates_one_finding() -> None:
    rig = Rig([MONITOR], weekly_rows({None: revenue(3, last=60_000)}))
    await rig.run()
    await rig.run()
    (f,) = await rig.findings()
    assert f.times_seen == 2


async def test_a_quiet_week_is_ok_and_an_empty_monitor_too() -> None:
    rig = Rig([MONITOR], weekly_rows({None: revenue(4)}))
    assert [o.status for o in await rig.run()] == ["ok"]
    empty = Rig([MONITOR], weekly_rows({}))
    (outcome,) = await empty.run()
    assert (outcome.status, outcome.series) == ("ok", 1)  # all zero: steady, not anomalous


async def test_unfit_and_failing_monitors_are_reported() -> None:
    no_money = {**MONITOR, "id": "orders-with-impact", "metric": "orders.order_count"}
    unknown = {**MONITOR, "id": "ghost", "metric": "orders.refunds", "impact": None}
    rig = Rig([no_money, unknown, MONITOR], QueryFailedError("the source is down"))
    outcomes = {o.monitor_id: o for o in await rig.run()}
    assert outcomes["orders-with-impact"].status == "skipped"
    assert "isn't a money metric" in outcomes["orders-with-impact"].message
    assert outcomes["ghost"].status == "skipped"
    assert (outcomes["weekly-revenue"].status, outcomes["weekly-revenue"].message) == (
        "failed",
        "the source is down",
    )
    assert len(rig.runner.asked) == 1  # only the fitting monitor ran


def test_the_container_loads_the_monitors(settings: Any, telemetry: Any) -> None:
    from app.container import build_container

    detector = build_container(settings, telemetry=telemetry).anomaly_detector
    assert {m.id for m in detector.monitors} >= {"weekly-revenue"}
    assert detector.version.startswith("v1@")


def test_weeks_used_by_the_tests_are_the_lookback() -> None:
    assert len(WEEKS) == 26
    assert WEEKS[-1] + timedelta(days=7) == date(2026, 11, 30)
