"""T3 (P3.5): the CubeCompiler against Cube Core on the ClickHouse seed. It passes the
QueryCompiler contract; every plan's compiled SQL, run straight on ClickHouse under the same
role, returns what Cube returns (so the statement P3.6 validates is the one that runs); dates,
booleans and HAVING filters behave; and a role Cube doesn't know is refused.

Needs `make infra-up` and `make infra-seed`. Writes the generated model into CUBE_MODEL_DIR."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from adapter_compiler_cube import CubeCompiler, cube_compiler
from app.sources import source_adapter_factory
from harness.config import load_settings
from harness.core import (
    AccessDeniedError,
    CompiledQuery,
    FakeClock,
    QueryCompiler,
    QueryIR,
    QueryPlan,
    SourceAdapter,
    SystemClock,
)
from harness.query import Planner
from harness.semantic import YamlSemanticStore
from testkit.contracts import QueryCompilerContract
from testkit.contracts.compiler import principal
from testkit.cube import write_starter_model

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})
ROLE: str = SETTINGS.sources["dw_ch"].role or ""
assert ROLE, "SOURCE__DW_CH__ROLE must be set"
NOW = datetime(2026, 12, 2, 9, tzinfo=UTC)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def model_written() -> None:
    """The starter model, generated into the directory Cube reads (it recompiles on change)."""
    await write_starter_model(SETTINGS)


@pytest.fixture
async def cube(model_written: None) -> AsyncIterator[CubeCompiler]:
    compiler = cube_compiler(SETTINGS, SystemClock())
    await compiler.warm([ROLE])
    yield compiler
    await compiler.close()


class TestCubeCompilerContract(QueryCompilerContract):
    @pytest.fixture
    def compiler(self, cube: CubeCompiler) -> QueryCompiler:
        return cube

    @pytest.fixture
    def db_role(self) -> str:
        return ROLE


# ------------------------------------------------------------------ against ClickHouse

PLANNER = Planner({"dw_ch": "clickhouse"}, FakeClock(NOW), max_rows=10_000, timezone="UTC")


async def _plan(ir: dict[str, Any]) -> QueryPlan:
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    return PLANNER.plan(QueryIR.model_validate(ir), model)


PLANS: dict[str, dict[str, Any]] = {
    "revenue by status, not cancelled": {
        "metrics": ["orders.revenue", "orders.order_count"],
        "dimensions": ["orders.order_status"],
        "filters": [{"member": "orders.is_cancelled", "op": "equals", "values": [False]}],
    },
    "monthly orders, March to June": {
        "metrics": ["orders.order_count"],
        "time": {
            "dimension": "orders.order_date",
            "period": {"kind": "absolute", "start": "2026-03-01", "end": "2026-06-30"},
            "granularity": "month",
        },
    },
    "cities with revenue over 2000, top 3": {
        "metrics": ["orders.revenue"],
        "dimensions": ["customers.city"],
        "filters": [{"member": "orders.revenue", "op": "gt", "values": [2000]}],
        "order_by": [{"member": "orders.revenue", "direction": "desc"}],
        "limit": 3,
    },
    "shipments by vehicle type (two joins)": {
        "metrics": ["shipments.shipment_count"],
        "dimensions": ["vehicles.vehicle_type"],
        "filters": [{"member": "orders.order_date", "op": "gte", "values": ["2026-06-01"]}],
    },
}


def _norm(value: object) -> object:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float | Decimal):
        return round(float(value), 4)
    text = str(value)
    try:
        return round(float(Decimal(text)), 4)
    except ArithmeticError:
        return text[:10] if len(text) >= 10 and text[4] == "-" else text  # dates by day


@pytest.fixture
async def source() -> AsyncIterator[SourceAdapter]:
    adapter = source_adapter_factory(SETTINGS, SystemClock())("dw_ch", SETTINGS.sources["dw_ch"])
    yield adapter
    close = getattr(adapter, "close", None)
    if callable(close):
        await close()


@pytest.mark.parametrize("name", list(PLANS))
async def test_the_compiled_sql_returns_what_cube_returns(
    cube: CubeCompiler, source: SourceAdapter, name: str
) -> None:
    plan = await _plan(PLANS[name])
    user = principal(ROLE)
    compiled = await cube.compile(plan, user)
    assert "?" not in compiled.statement.replace("'?'", "")
    via_cube = await cube.execute(plan, user)
    direct = await source.execute(compiled, user, max_rows=plan.fetch_limit, timeout_s=30)
    assert via_cube.rows, name
    assert sorted(map(repr, ([_norm(v) for v in r] for r in via_cube.rows))) == sorted(
        map(repr, ([_norm(v) for v in r] for r in direct.rows[: plan.limit]))
    ), name


async def test_numbers_match_clickhouse(cube: CubeCompiler, source: SourceAdapter) -> None:
    plan = await _plan(PLANS["revenue by status, not cancelled"])
    result = await cube.execute(plan, principal(ROLE))
    by_status = {r[0]: (r[1], r[2]) for r in result.rows}
    truth = await source.execute(
        CompiledQuery(
            engine="clickhouse",
            statement=(
                "SELECT order_status, sum(total_amount), count() FROM silver.order_summary FINAL"
                " WHERE is_cancelled != 1 GROUP BY order_status"
            ),
        ),
        principal(ROLE),
        max_rows=1000,
        timeout_s=30,
    )
    assert {r[0]: (_norm(r[1]), int(str(r[2]))) for r in truth.rows} == {
        k: (_norm(v[0]), v[1]) for k, v in by_status.items()
    }
    assert [c.name for c in result.columns] == [
        "orders.order_status",
        "orders.revenue",
        "orders.order_count",
    ]


async def test_the_window_and_its_buckets(cube: CubeCompiler) -> None:
    result = await cube.execute(
        await _plan(PLANS["monthly orders, March to June"]), principal(ROLE)
    )
    months = [str(r[0])[:7] for r in result.rows]
    assert months == sorted(months)
    assert set(months) <= {"2026-03", "2026-04", "2026-05", "2026-06"}
    assert all(isinstance(r[1], int) for r in result.rows)


async def test_an_unknown_role_is_refused(cube: CubeCompiler) -> None:
    plan = await _plan(PLANS["revenue by status, not cancelled"])
    with pytest.raises(AccessDeniedError):
        await cube.execute(plan, principal("no_such_role"))
