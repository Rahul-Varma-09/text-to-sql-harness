"""T3 (P3.6): the SQL validator on Cube's real SQL against the ClickHouse seed. EXPLAIN runs
as the user's role and its estimate is held to QUERY_MAX_ROWS_SCANNED; Cube's SQL passes
every static check; a role the source doesn't run as is refused before EXPLAIN.

Needs `make infra-up` and `make infra-seed`."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from adapter_compiler_cube import CubeCompiler, cube_compiler
from app.sources import source_adapter_factory
from harness.config import load_settings
from harness.core import CompiledQuery, FakeClock, QueryIR, QueryPlan, SourceAdapter, SystemClock
from harness.query import Planner, SqlIssueCode, SqlValidation, SqlValidator
from harness.semantic import YamlSemanticStore
from testkit.contracts.compiler import principal
from testkit.cube import write_starter_model

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})
ROLE: str = SETTINGS.sources["dw_ch"].role or ""
assert ROLE, "SOURCE__DW_CH__ROLE must be set"
PLANNER = Planner(
    {"dw_ch": "clickhouse"},
    FakeClock(datetime(2026, 12, 2, tzinfo=UTC)),
    max_rows=SETTINGS.query.max_rows,
    timezone="UTC",
)
SHIPMENTS_BY_VEHICLE: dict[str, Any] = {
    "metrics": ["shipments.shipment_count"],
    "dimensions": ["vehicles.vehicle_type"],
    "filters": [{"member": "orders.is_cancelled", "op": "equals", "values": [False]}],
}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def model_written() -> None:
    await write_starter_model(SETTINGS)


@pytest.fixture
async def cube(model_written: None) -> AsyncIterator[CubeCompiler]:
    compiler = cube_compiler(SETTINGS, SystemClock())
    yield compiler
    await compiler.close()


@pytest.fixture
async def source() -> AsyncIterator[SourceAdapter]:
    adapter = source_adapter_factory(SETTINGS, SystemClock())("dw_ch", SETTINGS.sources["dw_ch"])
    yield adapter
    close = getattr(adapter, "close", None)
    if callable(close):
        await close()


async def _compiled(cube: CubeCompiler, ir: dict[str, Any]) -> tuple[QueryPlan, CompiledQuery]:
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    plan = PLANNER.plan(QueryIR.model_validate(ir), model)
    return plan, await cube.compile(plan, principal(ROLE))


async def _validate(
    cube: CubeCompiler, source: SourceAdapter, max_rows_scanned: int, role: str = ROLE
) -> SqlValidation:
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    plan, compiled = await _compiled(cube, SHIPMENTS_BY_VEHICLE)
    validator = SqlValidator(
        {"dw_ch": ROLE},
        {"dw_ch": SETTINGS.sources["dw_ch"].query_roles},
        max_rows_scanned=max_rows_scanned,
    )
    return await validator.validate(compiled, plan, model, principal(role), source)


async def test_cubes_sql_passes_with_its_cost(cube: CubeCompiler, source: SourceAdapter) -> None:
    result = await _validate(cube, source, SETTINGS.query.max_rows_scanned)
    assert result.ok, result.issues
    assert result.rows_scanned is not None
    assert result.rows_scanned > 0  # three tables read: shipments, trips, vehicles (and orders)


async def test_the_estimate_is_held_to_the_limit(cube: CubeCompiler, source: SourceAdapter) -> None:
    first = await _validate(cube, source, SETTINGS.query.max_rows_scanned)
    assert first.rows_scanned is not None
    at_limit = await _validate(cube, source, first.rows_scanned)
    assert at_limit.ok
    over = await _validate(cube, source, first.rows_scanned - 1)
    assert [i.code for i in over.issues] == [SqlIssueCode.TOO_COSTLY]


async def test_another_role_is_refused_before_explain(
    cube: CubeCompiler, source: SourceAdapter
) -> None:
    result = await _validate(cube, source, SETTINGS.query.max_rows_scanned, role="analyst_rw")
    assert [i.code for i in result.issues] == [SqlIssueCode.ROLE_NOT_ALLOWED]
    assert result.rows_scanned is None
