"""T3 (P5.3): Postgres through Cube. The generated model puts the test-only ``pg_vehicles``
entity on the ``dw_pg`` source (the seed's modelled tables mirrored into Postgres); a question on
it compiles to Postgres SQL, passes the validator (EXPLAIN on Postgres), and runs through Cube
as the user's own role, so Postgres' row-level security applies: ``harness_pune`` sees only
Pune's vehicles, as it does on ClickHouse.

Needs `make infra-up` and `make infra-seed`."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import pytest_asyncio

from adapter_compiler_cube import CubeCompiler, cube_compiler
from app.sources import source_adapter_factory
from harness.config import load_settings
from harness.core import FakeClock, QueryIR, SemanticModel, SystemClock
from harness.query import Execution, Executor, Planner, SourcePool, SqlValidator
from harness.semantic import YamlSemanticStore
from testkit.contracts.compiler import principal
from testkit.cube import POSTGRES_SOURCE, with_postgres_model, write_starter_model
from testkit.seed import load_infra_env

pytestmark = [pytest.mark.cube, pytest.mark.postgres]

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})
SOURCE = SETTINGS.sources[POSTGRES_SOURCE]
PUNE_ROLE = load_infra_env().pune_user
ENGINES = {sid: source.adapter for sid, source in SETTINGS.sources.items()}
VEHICLES_BY_CITY = QueryIR(metrics=("pg_vehicles.vehicle_count",), dimensions=("pg_vehicles.city",))

Chain = tuple[CubeCompiler, SqlValidator, Executor, SourcePool, SemanticModel]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def model(tmp_path_factory: pytest.TempPathFactory) -> SemanticModel:
    await write_starter_model(SETTINGS, postgres=True)
    directory = with_postgres_model(tmp_path_factory.mktemp("semantic") / "model")
    return await YamlSemanticStore(directory).load()


@pytest.fixture
async def chain(model: SemanticModel) -> AsyncIterator[Chain]:
    compiler = cube_compiler(SETTINGS, SystemClock())
    pool = SourcePool(SETTINGS.sources, source_adapter_factory(SETTINGS, SystemClock()))
    validator = SqlValidator(
        {sid: s.role for sid, s in SETTINGS.sources.items()},
        {sid: s.query_roles for sid, s in SETTINGS.sources.items()},
        max_rows_scanned=SETTINGS.query.max_rows_scanned,
    )
    executor = Executor(compiler, top_n=3, max_bars=50, max_series=6, label_chars=12)
    yield compiler, validator, executor, pool, model
    await compiler.close()
    await pool.close()


def _planner() -> Planner:
    return Planner(
        ENGINES, FakeClock(datetime(2026, 12, 2, tzinfo=UTC)), max_rows=100, timezone="UTC"
    )


async def _ask(chain: Chain, role: str, ir: QueryIR = VEHICLES_BY_CITY) -> Execution:
    compiler, validator, executor, pool, model = chain
    plan = _planner().plan(ir, model)
    user = principal(role)
    compiled = await compiler.compile(plan, user)
    assert compiled.engine == ENGINES[plan.source_id]
    validation = await validator.validate(compiled, plan, model, user, pool.get(plan.source_id))
    assert validation.ok, validation.issues
    return await executor.run(plan, validation, user)


async def test_cube_writes_postgres_sql_with_its_values_inlined(chain: Chain) -> None:
    compiler, _, _, pool, model = chain
    ir = QueryIR.model_validate(
        {
            **VEHICLES_BY_CITY.model_dump(),
            "filters": [{"member": "pg_vehicles.city", "op": "in", "values": ["Pune", "O'Hare"]}],
        }
    )
    plan = _planner().plan(ir, model)
    assert SOURCE.role is not None
    compiled = await compiler.compile(plan, principal(SOURCE.role))
    assert "silver.sz_vehicle" in compiled.statement
    assert "IN ('Pune', 'O''Hare')" in compiled.statement
    assert "$1" not in compiled.statement
    # the inlined statement is what the source itself runs
    result = await pool.get(POSTGRES_SOURCE).execute(
        compiled, principal(SOURCE.role), max_rows=10, timeout_s=10
    )
    assert [row[0] for row in result.rows] == ["Pune"]


async def test_row_level_security_applies_to_the_users_role(chain: Chain) -> None:
    assert SOURCE.role is not None
    everyone = await _ask(chain, SOURCE.role)
    pune = await _ask(chain, PUNE_ROLE)
    all_cities = {row[0]: row[1] for row in everyone.result.rows}
    assert len(all_cities) > 1
    assert "Pune" in all_cities
    assert pune.result.rows == (("Pune", all_cities["Pune"]),)  # the policy's rows, no others
    assert pune.summary.metrics[0].total == all_cities["Pune"]


@pytest.mark.clickhouse
async def test_postgres_and_clickhouse_agree_on_the_seed(chain: Chain) -> None:
    assert SOURCE.role is not None
    on_postgres = await _ask(chain, SOURCE.role)
    on_clickhouse = await _ask(
        chain,
        SOURCE.role,
        QueryIR(metrics=("vehicles.vehicle_count",), dimensions=("vehicles.city",)),
    )
    assert sorted(on_postgres.result.rows, key=str) == sorted(on_clickhouse.result.rows, key=str)
