"""T3 (P3.7): a question runs as the user's own database role, so the source's row policies
apply to the user. The seed's `harness_pune` role has a ClickHouse row policy that shows only
Pune's vehicles; the same question through the whole chain (plan, compile, validate, execute)
answers differently for it and for the source's own role. A role the source doesn't list in
QUERY_ROLES never runs.

Needs `make infra-up` and `make infra-seed`."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import pytest_asyncio

from adapter_compiler_cube import CubeCompiler, cube_compiler
from app.sources import source_adapter_factory
from harness.config import load_settings
from harness.core import FakeClock, QueryIR, SystemClock
from harness.query import (
    ChartType,
    Execution,
    Executor,
    Planner,
    SourcePool,
    SqlIssueCode,
    SqlValidator,
)
from harness.semantic import YamlSemanticStore
from testkit.contracts.compiler import principal
from testkit.cube import write_starter_model
from testkit.seed import load_infra_env

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})
SOURCE = SETTINGS.sources["dw_ch"]
PUNE_ROLE = load_infra_env().pune_user
VEHICLES_BY_CITY = QueryIR(metrics=("vehicles.vehicle_count",), dimensions=("vehicles.city",))


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def model_written() -> None:
    await write_starter_model(SETTINGS)


@pytest.fixture
async def chain(
    model_written: None,
) -> AsyncIterator[tuple[CubeCompiler, SqlValidator, Executor, SourcePool]]:
    compiler = cube_compiler(SETTINGS, SystemClock())
    pool = SourcePool(SETTINGS.sources, source_adapter_factory(SETTINGS, SystemClock()))
    validator = SqlValidator(
        {"dw_ch": SOURCE.role},
        {"dw_ch": SOURCE.query_roles},
        max_rows_scanned=SETTINGS.query.max_rows_scanned,
    )
    executor = Executor(compiler, top_n=3, max_bars=50, max_series=6, label_chars=12)
    yield compiler, validator, executor, pool
    await compiler.close()
    await pool.close()


async def _ask(
    chain: tuple[CubeCompiler, SqlValidator, Executor, SourcePool], role: str
) -> Execution:
    compiler, validator, executor, pool = chain
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    planner = Planner(
        {"dw_ch": "clickhouse"},
        FakeClock(datetime(2026, 12, 2, tzinfo=UTC)),
        max_rows=100,
        timezone="UTC",
    )
    plan = planner.plan(VEHICLES_BY_CITY, model)
    user = principal(role)
    compiled = await compiler.compile(plan, user)
    validation = await validator.validate(compiled, plan, model, user, pool.get("dw_ch"))
    assert validation.ok, validation.issues
    return await executor.run(plan, validation, user)


async def test_row_policies_apply_to_the_users_role(
    chain: tuple[CubeCompiler, SqlValidator, Executor, SourcePool],
) -> None:
    assert SOURCE.role is not None
    everyone = await _ask(chain, SOURCE.role)
    pune = await _ask(chain, PUNE_ROLE)
    all_cities = {row[0]: row[1] for row in everyone.result.rows}
    assert len(all_cities) > 1
    assert "Pune" in all_cities
    assert pune.result.rows == (("Pune", all_cities["Pune"]),)  # the policy's rows, no others
    (count,) = pune.summary.metrics
    assert count.total == all_cities["Pune"]
    assert pune.chart.type is ChartType.BAR
    assert everyone.summary.metrics[0].total == sum(
        v for v in all_cities.values() if isinstance(v, int)
    )


async def test_a_role_the_source_does_not_list_never_runs(
    chain: tuple[CubeCompiler, SqlValidator, Executor, SourcePool],
) -> None:
    compiler, validator, _, pool = chain
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    planner = Planner(
        {"dw_ch": "clickhouse"},
        FakeClock(datetime(2026, 12, 2, tzinfo=UTC)),
        max_rows=100,
        timezone="UTC",
    )
    plan = planner.plan(VEHICLES_BY_CITY, model)
    assert SOURCE.role is not None
    compiled = await compiler.compile(plan, principal(SOURCE.role))
    validation = await validator.validate(
        compiled, plan, model, principal("analyst_rw"), pool.get("dw_ch")
    )
    assert [i.code for i in validation.issues] == [SqlIssueCode.ROLE_NOT_ALLOWED]
