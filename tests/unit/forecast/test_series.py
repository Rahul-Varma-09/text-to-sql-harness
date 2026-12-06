"""Series builder (P8.1): certified metrics as time series at every level of their hierarchy;
shape, gaps, coherence, caps and what gets skipped."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.container import build_container
from harness.config import Settings
from harness.core import (
    Granularity,
    QueryFailedError,
    QueryIR,
    QueryResult,
    RelativeRange,
    ResultColumn,
    SemanticModel,
)
from harness.forecast import (
    ForecastError,
    SeriesBuilder,
    SeriesNode,
    SeriesSet,
    SeriesSpec,
    fit,
    incoherence,
    load_series,
)
from harness.observability import Telemetry, Tracer
from harness.semantic import YamlSemanticStore

REPO = Path(__file__).resolve().parents[3]
TODAY = date(2026, 12, 4)  # a Friday; the current week starts Monday 30 November
LAST_WEEK = date(2026, 11, 23)
STATE, CITY = "customers.state", "customers.city"
TIME = "orders.order_date.week"


def week(n: int) -> date:
    """The start of the n-th of the 10 weeks read (0 is the oldest)."""
    return LAST_WEEK - timedelta(weeks=9 - n)


async def seed_model(*certified: str) -> SemanticModel:
    """The seed's semantic model with ``certified`` metrics certified."""
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    entities = tuple(
        e.model_copy(
            update={
                "metrics": tuple(
                    m.model_copy(update={"certified": f"{e.name}.{m.name}" in certified})
                    for m in e.metrics
                )
            }
        )
        for e in model.entities
    )
    return model.model_copy(update={"entities": entities})


def spec(**kw: Any) -> SeriesSpec:
    fields: dict[str, Any] = {
        "id": "weekly-revenue",
        "title": "Weekly revenue",
        "domain": "sales",
        "metric": "orders.revenue",
        "time": "orders.order_date",
        "granularity": "week",
        "lookback": 10,
        "hierarchy": [STATE, CITY],
        "min_history": 4,
        **kw,
    }
    return SeriesSpec.model_validate(fields)


@dataclass(frozen=True)
class Rows:
    keys: Sequence[str]
    result: QueryResult


def iso(at: date | str | None) -> str | None:
    """A period as the source sends it (Cube: an ISO timestamp)."""
    return f"{at.isoformat()}T00:00:00.000" if isinstance(at, date) else at


def rows(keys: Sequence[str], data: Sequence[Sequence[Any]], *, truncated: bool = False) -> Rows:
    columns = tuple(ResultColumn(name=k, native_type="number") for k in keys)
    return Rows(
        keys=keys,
        result=QueryResult(
            columns=columns, rows=tuple(map(tuple, data)), truncated=truncated, elapsed_ms=1
        ),
    )


Fact = tuple[str | None, str | None, date | str | None, float]
"""(state, city, period, value): one record of the warehouse."""


class Warehouse:
    """Answers each level's query by summing ``facts`` the way the source would; a level can
    be overridden, cut, or made to fail."""

    def __init__(self, facts: Sequence[Fact], metric: str = "orders.revenue") -> None:
        self.facts = list(facts)
        self.metric = metric
        self.asked: list[QueryIR] = []
        self.override: dict[int, Rows | Exception] = {}

    async def run(self, ir: QueryIR) -> Rows:
        self.asked.append(ir)
        level = len(ir.dimensions)
        if level in self.override:
            answer = self.override[level]
            if isinstance(answer, Exception):
                raise answer
            return answer
        sums: dict[tuple[Any, ...], float] = defaultdict(float)
        for state, city, at, value in self.facts:
            sums[(*(state, city)[:level], at)] += value
        keys = [*ir.dimensions, TIME, self.metric]
        return rows(keys, [[*k[:-1], iso(k[-1]), v] for k, v in sums.items()])


def builder(
    warehouse: Warehouse,
    *specs: SeriesSpec,
    max_series: int = 100,
    tolerance: float = 0.001,
    tracer: Tracer | None = None,
) -> SeriesBuilder:
    return SeriesBuilder(
        specs or (spec(),),
        "v1@test",
        warehouse,
        today=lambda: TODAY,
        max_rows=1000,
        max_series=max_series,
        tolerance=tolerance,
        tracer=tracer,
    )


async def build(warehouse: Warehouse, the_spec: SeriesSpec | None = None, **kw: Any) -> SeriesSet:
    the_spec = the_spec or spec()
    model = await seed_model("orders.revenue", "orders.order_count", "orders.avg_order_value")
    return await builder(warehouse, the_spec, **kw).build_one(the_spec, model)


FULL: list[Fact] = [
    (state, city, week(n), base + n)
    for state, city, base in (
        ("KA", "Bengaluru", 100.0),
        ("KA", "Mysuru", 20.0),
        ("TS", "Hyderabad", 50.0),
    )
    for n in range(10)
]


# ------------------------------------------------------------------ specs and the file


async def test_the_shipped_series_fit_the_seed_once_certified() -> None:
    version, specs = load_series(REPO / "forecast" / "series.yaml")
    assert version.startswith("v1@")
    assert {s.id for s in specs} == {"weekly-revenue", "weekly-orders", "monthly-revenue"}
    model = await seed_model("orders.revenue", "orders.order_count")
    assert {s.id: fit(s, model, max_rows=10000) for s in specs} == {s.id: [] for s in specs}


async def test_an_uncertified_metric_is_skipped_with_who_certifies_it() -> None:
    model = await seed_model()
    built = await builder(Warehouse(FULL)).build_one(spec(), model)
    assert built.status == "skipped"
    assert built.nodes == ()
    assert any("isn't certified; a sales Domain Head certifies it" in n for n in built.notes)


async def test_a_hierarchy_needs_a_sum_or_count() -> None:
    model = await seed_model("orders.avg_order_value")
    problems = fit(spec(metric="orders.avg_order_value"), model, max_rows=1000)
    assert any("a hierarchy needs a sum or count" in p for p in problems)
    assert fit(spec(metric="orders.avg_order_value", hierarchy=[]), model, max_rows=1000) == []


async def test_unknown_members_and_time_levels_dont_fit() -> None:
    model = await seed_model("orders.revenue")
    assert fit(spec(hierarchy=["customers.nowhere"]), model, max_rows=1000)
    problems = fit(spec(hierarchy=["customers.registered_at"]), model, max_rows=1000)
    assert any("time dimension" in p for p in problems)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"hierarchy": [STATE, STATE]}, "appears twice"),
        ({"hierarchy": ["orders.order_date"]}, "time dimension"),
        ({"lookback": 5, "min_history": 6}, "shorter than min_history"),
        ({"hierarchy": ["a.b", "a.c", "a.d", "a.e"]}, "at most 3"),
        ({"colour": "red"}, "Extra inputs"),
    ],
)
def test_bad_specs_are_refused(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        spec(**change)


def test_the_file_refuses_duplicate_ids_and_bad_yaml(tmp_path: Path) -> None:
    one = "  - {id: a, title: A, domain: sales, metric: orders.revenue, time: orders.order_date, granularity: week, lookback: 10}\n"  # noqa: E501
    path = tmp_path / "series.yaml"
    path.write_text("version: 1\nseries:\n" + one + one)
    with pytest.raises(ForecastError, match="used more than once: a"):
        load_series(path)
    path.write_text("version: 1\nseries: [\n")
    with pytest.raises(ForecastError, match="isn't valid YAML"):
        load_series(path)
    path.write_text("version: 0\n")
    with pytest.raises(ForecastError, match="malformed"):
        load_series(path)
    with pytest.raises(ForecastError, match="can't be read"):
        load_series(tmp_path / "missing.yaml")


def test_an_unknown_series_is_an_error() -> None:
    with pytest.raises(ForecastError, match="no forecast series 'nope'"):
        builder(Warehouse(FULL)).spec("nope")


# ------------------------------------------------------------------ shape


async def test_one_query_per_level_over_complete_periods() -> None:
    warehouse = Warehouse(FULL)
    await build(warehouse)
    assert [ir.dimensions for ir in warehouse.asked] == [(), (STATE,), (STATE, CITY)]
    for ir in warehouse.asked:
        assert ir.metrics == ("orders.revenue",)
        assert ir.time is not None
        assert ir.time.granularity is Granularity.WEEK
        assert ir.time.period == RelativeRange(unit=Granularity.WEEK, count=10)


async def test_series_shape_every_level_and_path_keys() -> None:
    built = await build(Warehouse(FULL))
    assert built.status == "ok"
    assert built.periods == tuple(week(n) for n in range(10))
    assert built.periods[-1] == LAST_WEEK  # the current, partial week is never read
    assert built.levels == (STATE, CITY)
    assert built.version == "weekly-revenue@v1@test"
    assert [len(built.level(n)) for n in range(3)] == [1, 2, 3]
    total = built.node(())
    assert total is not None
    assert total.values == tuple(170.0 + 3 * n for n in range(10))
    assert (total.first, total.last, total.gaps, total.short) == (0, 9, (), False)
    ka = ((STATE, "KA"),)
    assert [n.key for n in built.children(ka)] == [
        ((STATE, "KA"), (CITY, "Bengaluru")),
        ((STATE, "KA"), (CITY, "Mysuru")),
    ]
    mysuru = built.children(ka)[1]
    assert mysuru.parent == ka
    assert mysuru.label == "state KA, city Mysuru"
    assert total.label == "overall"
    assert built.incoherence == 0.0
    assert built.notes == ()


async def test_a_city_name_in_two_states_is_two_series() -> None:
    facts: list[Fact] = [
        (state, "Aurangabad", week(n), 10.0) for state in ("MH", "BR") for n in range(10)
    ]
    built = await build(Warehouse(facts))
    cities = built.level(2)
    assert [n.key for n in cities] == [
        ((STATE, "BR"), (CITY, "Aurangabad")),
        ((STATE, "MH"), (CITY, "Aurangabad")),
    ]
    assert built.incoherence == 0.0


async def test_periods_come_as_iso_dates_or_timestamps_and_outside_ones_are_ignored() -> None:
    facts: list[Fact] = [
        ("KA", "Bengaluru", week(0).isoformat(), 5.0),
        ("KA", "Bengaluru", week(1), 7.0),
        ("KA", "Bengaluru", LAST_WEEK + timedelta(weeks=1), 99.0),  # the current week
    ]
    built = await build(Warehouse(facts), spec(min_history=3))
    total = built.node(())
    assert total is not None
    assert total.values[:2] == (5.0, 7.0)
    assert 99.0 not in total.values


# ------------------------------------------------------------------ gaps


async def test_a_late_starter_begins_at_its_first_data_and_a_missing_week_is_zero() -> None:
    facts = [f for f in FULL if f[1] != "Mysuru"] + [
        ("KA", "Mysuru", week(n), 20.0)
        for n in (3, 4, 6, 7, 8, 9)  # opened in week 3; none in 5
    ]
    built = await build(Warehouse(facts))
    mysuru = built.node(((STATE, "KA"), (CITY, "Mysuru")))
    assert mysuru is not None
    assert mysuru.first == 3
    assert mysuru.values[:3] == (None, None, None)  # didn't exist yet: not zero
    assert mysuru.values[5] == 0.0  # existed, sold nothing
    assert mysuru.gaps == (5,)
    assert mysuru.history == (20.0, 20.0, 0.0, 20.0, 20.0, 20.0, 20.0)
    assert built.incoherence == 0.0  # before it opened counts as 0 in the sum


async def test_a_non_additive_gap_stays_unknown() -> None:
    the_spec = spec(metric="orders.avg_order_value", hierarchy=[])
    facts: list[Fact] = [(None, None, week(n), 300.0) for n in range(10) if n != 4]
    built = await build(Warehouse(facts, metric="orders.avg_order_value"), the_spec)
    total = built.node(())
    assert total is not None
    assert not built.additive
    assert total.values[4] is None
    assert total.gaps == (4,)


async def test_trailing_weeks_with_no_data_are_gaps_and_last_says_when_it_stopped() -> None:
    facts: list[Fact] = [("KA", "Mysuru", week(n), 10.0) for n in range(6)]
    built = await build(Warehouse(facts))
    city = built.level(2)[0]
    assert city.last == 5
    assert city.gaps == (6, 7, 8, 9)
    assert city.values[6:] == (0.0, 0.0, 0.0, 0.0)


async def test_too_little_history_is_short() -> None:
    facts = [*FULL, ("TS", "Warangal", week(8), 4.0), ("TS", "Warangal", week(9), 5.0)]
    built = await build(Warehouse(facts))
    warangal = built.node(((STATE, "TS"), (CITY, "Warangal")))
    assert warangal is not None
    assert warangal.short  # 2 weeks < min_history 4
    assert not any(n.short for n in built.nodes if n is not warangal)


async def test_an_unset_city_is_a_child_of_its_own() -> None:
    facts = [*FULL, *[("KA", None, week(n), 3.0) for n in range(10)]]
    built = await build(Warehouse(facts))
    ka = built.children(((STATE, "KA"),))
    assert [n.key[-1] for n in ka] == [(CITY, "Bengaluru"), (CITY, "Mysuru"), (CITY, None)]
    assert ka[-1].label == "state KA, city not set"
    assert built.incoherence == 0.0


async def test_rows_without_a_date_are_left_out_and_counted() -> None:
    facts = [*FULL, ("KA", "Bengaluru", None, 1000.0)]
    built = await build(Warehouse(facts))
    assert built.undated_rows == 1
    assert "1 rows had no order date and are left out" in built.notes


async def test_no_data_at_all_is_empty() -> None:
    built = await build(Warehouse([]))
    assert built.status == "empty"
    total = built.node(())
    assert total is not None
    assert total.first is None
    assert total.values == (None,) * 10
    assert "no data in the window" in built.notes


# ------------------------------------------------------------------ coherence and caps


def test_incoherence_is_the_largest_relative_gap() -> None:
    parent = SeriesNode(key=(), level=0, values=(100.0, 50.0), first=0, last=1, short=False)
    kids = [
        SeriesNode(key=((STATE, s),), level=1, values=v, first=0, last=1, short=False)
        for s, v in (("A", (60.0, 25.0)), ("B", (40.0, None)))
    ]
    assert incoherence([parent], kids) == pytest.approx(0.5)  # 50 against 25
    assert incoherence([parent], []) == 1.0


async def test_levels_that_disagree_are_noted() -> None:
    warehouse = Warehouse(FULL)
    total = await warehouse.run(spec().query(0))
    warehouse.asked.clear()
    bumped = [
        [at, value * 1.1 if at == iso(week(9)) else value]  # type: ignore[operator]
        for at, value in total.result.rows
    ]
    warehouse.override[0] = rows(total.keys, bumped)
    built = await build(warehouse)
    assert built.status == "ok"
    assert built.incoherence == pytest.approx(0.1 / 1.1)
    assert any("the levels disagree by up to 9.09%" in n for n in built.notes)
    assert (await build(warehouse, tolerance=0.5)).notes == ()


async def test_a_level_cut_at_the_row_cap_is_left_out_with_deeper_ones() -> None:
    warehouse = Warehouse(FULL)
    warehouse.override[2] = rows([STATE, CITY, TIME, "orders.revenue"], [], truncated=True)
    built = await build(warehouse)
    assert built.status == "partial"
    assert built.levels == (STATE,)
    assert built.level(2) == ()
    assert any("level 2 (customers.city) was cut at the row cap" in n for n in built.notes)


async def test_a_total_cut_at_the_row_cap_fails() -> None:
    warehouse = Warehouse(FULL)
    warehouse.override[0] = rows([TIME, "orders.revenue"], [], truncated=True)
    built = await build(warehouse)
    assert built.status == "failed"
    assert built.nodes == ()
    assert len(warehouse.asked) == 1  # deeper levels aren't read


async def test_a_failing_level_keeps_the_ones_above() -> None:
    warehouse = Warehouse(FULL)
    warehouse.override[1] = QueryFailedError("the source is down")
    built = await build(warehouse)
    assert built.status == "partial"
    assert built.levels == ()
    assert [n.key for n in built.nodes] == [()]
    assert any("level 1 (customers.state) failed: the source is down" in n for n in built.notes)


async def test_too_many_series_stops_at_the_level_that_crosses_the_cap() -> None:
    built = await build(Warehouse(FULL), max_series=4)  # 1 + 2 fits; + 3 cities doesn't
    assert built.status == "partial"
    assert built.levels == (STATE,)
    assert any("would make 6 series, past the 4 allowed" in n for n in built.notes)


# ------------------------------------------------------------------ the builder


async def test_build_runs_every_spec_and_traces_each(
    spans: InMemorySpanExporter, telemetry: Telemetry
) -> None:
    specs = (spec(), spec(id="weekly-orders", metric="orders.order_count"))
    model = await seed_model("orders.revenue")
    tracer = Tracer("forecast", telemetry.provider)
    built = await builder(Warehouse(FULL), *specs, tracer=tracer).build(model)
    assert [(b.spec_id, b.status) for b in built] == [
        ("weekly-revenue", "ok"),
        ("weekly-orders", "skipped"),  # order_count isn't certified here
    ]
    traced = [s for s in spans.get_finished_spans() if s.name == "forecast.series"]
    assert [s.attributes["t2s.forecast.series_id"] for s in traced] == [  # type: ignore[index]
        "weekly-revenue",
        "weekly-orders",
    ]
    assert traced[0].attributes["t2s.forecast.nodes"] == 6  # type: ignore[index]
    assert traced[1].attributes["t2s.forecast.status"] == "skipped"  # type: ignore[index]


def test_the_container_loads_the_shipped_series(settings: Settings, telemetry: Telemetry) -> None:
    built = build_container(settings, telemetry=telemetry).series_builder
    assert [s.id for s in built.specs] == ["weekly-revenue", "weekly-orders", "monthly-revenue"]
    assert built.spec("monthly-revenue").granularity is Granularity.MONTH
