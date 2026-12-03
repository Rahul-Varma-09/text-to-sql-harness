"""P3.6 SQL validator: the forbidden-query fixtures are refused with the right reason, Cube's
real SQL passes, the allow-list is exactly the plan's tables, the role policy, and the
EXPLAIN cost limit (on a scripted source)."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from harness.core import (
    CompiledQuery,
    ExplainResult,
    FakeClock,
    Principal,
    QueryFailedError,
    QueryIR,
    QueryPlan,
    SourceAdapter,
)
from harness.observability import Tracer
from harness.query import (
    Planner,
    SqlIssueCode,
    SqlValidation,
    SqlValidator,
    allowed_tables,
    check_statement,
)
from harness.semantic import YamlSemanticStore
from testkit.contracts.compiler import principal

REPO = Path(__file__).resolve().parents[3]
FIXTURES = yaml.safe_load((Path(__file__).parent / "fixtures" / "sql_checks.yaml").read_text())
MODEL = asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load())
ALLOWED = frozenset(
    {
        "silver.order_summary",
        "silver.customer_master",
        "silver.sz_shipment",
        "silver.sz_trip",
        "silver.sz_vehicle",
    }
)
PLANNER = Planner(
    {"dw_ch": "clickhouse"},
    FakeClock(datetime(2026, 12, 2, tzinfo=UTC)),
    max_rows=10_000,
    timezone="UTC",
)


def _codes(sql: str) -> list[str]:
    return [
        i.code.value for i in check_statement(sql, "clickhouse", allowed=ALLOWED, max_limit=10_001)
    ]


@pytest.mark.parametrize("sql", FIXTURES["allowed"])
def test_cubes_sql_passes(sql: str) -> None:
    assert _codes(sql) == []


@pytest.mark.parametrize(
    ("sql", "code"),
    [(f["sql"], f["code"]) for f in FIXTURES["forbidden"]],
    ids=[f["sql"][:50] for f in FIXTURES["forbidden"]],
)
def test_forbidden_queries_are_refused(sql: str, code: str) -> None:
    assert code in _codes(sql)


def test_every_issue_code_has_a_fixture_or_a_test() -> None:
    fixtures = {f["code"] for f in FIXTURES["forbidden"]}
    elsewhere = {"engine", "no_role", "role_not_allowed", "too_costly", "explain_failed"}
    assert fixtures | elsewhere == {c.value for c in SqlIssueCode}


def _plan(ir: dict[str, Any]) -> QueryPlan:
    return PLANNER.plan(QueryIR.model_validate(ir), MODEL)


SHIPMENTS_BY_VEHICLE = {
    "metrics": ["shipments.shipment_count"],
    "dimensions": ["vehicles.vehicle_type"],
}


def test_the_allow_list_is_the_plans_tables_and_their_joins() -> None:
    assert allowed_tables(_plan(SHIPMENTS_BY_VEHICLE), MODEL) == {
        "silver.sz_shipment",
        "silver.sz_trip",  # the join in between
        "silver.sz_vehicle",
    }
    assert allowed_tables(_plan({"metrics": ["orders.revenue"]}), MODEL) == {"silver.order_summary"}


def _compiled(sql: str, engine: str = "clickhouse") -> CompiledQuery:
    return CompiledQuery(engine=engine, statement=sql)


CUBE_SQL = FIXTURES["allowed"][2]  # shipments by vehicle type, LIMIT 5


def test_role_policy() -> None:
    validator = SqlValidator(
        {"dw_ch": "harness_ro"}, {"dw_ch": ["harness_pune"]}, max_rows_scanned=1000
    )
    plan = _plan({**SHIPMENTS_BY_VEHICLE, "limit": 5})
    ok = validator.check(_compiled(CUBE_SQL), plan, MODEL, principal("harness_ro"))
    assert ok == []
    no_role = validator.check(_compiled(CUBE_SQL), plan, MODEL, principal(None))
    assert [i.code for i in no_role] == [SqlIssueCode.NO_ROLE]
    other = validator.check(_compiled(CUBE_SQL), plan, MODEL, principal("analyst_rw"))
    assert [i.code for i in other] == [SqlIssueCode.ROLE_NOT_ALLOWED]
    query_role = validator.check(_compiled(CUBE_SQL), plan, MODEL, principal("harness_pune"))
    assert query_role == []  # one of the source's QUERY_ROLES
    anyone = SqlValidator({"dw_ch": None}, {}, max_rows_scanned=1000)  # a source with no fixed role
    assert anyone.check(_compiled(CUBE_SQL), plan, MODEL, principal("analyst_rw")) == []


def test_the_engine_must_be_the_sources() -> None:
    validator = SqlValidator(
        {"dw_ch": "harness_ro"}, {"dw_ch": ["harness_pune"]}, max_rows_scanned=1000
    )
    plan = _plan({**SHIPMENTS_BY_VEHICLE, "limit": 5})
    issues = validator.check(_compiled(CUBE_SQL, "postgres"), plan, MODEL, principal("harness_ro"))
    assert [i.code for i in issues] == [SqlIssueCode.ENGINE]


def test_the_limit_follows_the_plan() -> None:
    validator = SqlValidator({"dw_ch": None}, {}, max_rows_scanned=1000)
    plan = _plan({**SHIPMENTS_BY_VEHICLE, "limit": 3})  # Cube's LIMIT 5 is too many
    issues = validator.check(_compiled(CUBE_SQL), plan, MODEL, principal("harness_ro"))
    assert [i.code for i in issues] == [SqlIssueCode.LIMIT_TOO_HIGH]


class ScriptedSource:
    """Only EXPLAIN, answered from a script."""

    def __init__(self, rows: int | None = None, error: Exception | None = None) -> None:
        self.rows, self.error = rows, error
        self.explained: list[tuple[str, str | None]] = []

    async def explain(self, query: CompiledQuery, principal: Principal) -> ExplainResult:
        self.explained.append((query.statement, principal.db_role))
        if self.error is not None:
            raise self.error
        return ExplainResult(estimated_rows_scanned=self.rows, plan="ReadFromMergeTree")


async def _validate(
    source: ScriptedSource,
    sql: str = CUBE_SQL,
    tracer: Tracer | None = None,
    role: str = "harness_ro",
) -> SqlValidation:
    validator = SqlValidator(
        {"dw_ch": "harness_ro"}, {"dw_ch": ["harness_pune"]}, max_rows_scanned=1000, tracer=tracer
    )
    plan = _plan({**SHIPMENTS_BY_VEHICLE, "limit": 5})
    return await validator.validate(
        _compiled(sql), plan, MODEL, principal(role), cast(SourceAdapter, source)
    )


async def test_the_cost_is_checked_with_explain() -> None:
    source = ScriptedSource(rows=1000)
    result = await _validate(source)
    assert (result.ok, result.rows_scanned) == (True, 1000)
    assert source.explained == [(CUBE_SQL.strip(), "harness_ro")]


async def test_explain_runs_as_the_sources_own_role() -> None:
    source = ScriptedSource(rows=10)
    result = await _validate(source, role="harness_pune")  # a query role of the source
    assert result.ok
    assert source.explained == [(CUBE_SQL.strip(), "harness_ro")]


async def test_too_many_rows_scanned_is_refused() -> None:
    result = await _validate(ScriptedSource(rows=1001))
    assert [i.code for i in result.issues] == [SqlIssueCode.TOO_COSTLY]
    assert result.rows_scanned == 1001
    assert "1,001" in result.issues[0].message


async def test_an_engine_that_cannot_estimate_is_let_through() -> None:
    result = await _validate(ScriptedSource(rows=None))
    assert (result.ok, result.rows_scanned) == (True, None)


async def test_a_failed_explain_refuses() -> None:
    result = await _validate(ScriptedSource(error=QueryFailedError("Unknown column")))
    assert [i.code for i in result.issues] == [SqlIssueCode.EXPLAIN_FAILED]
    assert "Unknown column" not in result.issues[0].message


async def test_explain_is_skipped_when_the_static_checks_fail() -> None:
    source = ScriptedSource(rows=1)
    result = await _validate(source, "DROP TABLE silver.sz_vehicle")
    assert [i.code for i in result.issues] == [SqlIssueCode.NOT_A_SELECT]
    assert source.explained == []


async def test_one_span_with_the_outcome() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    await _validate(ScriptedSource(rows=5000), tracer=Tracer("query", provider))
    (span,) = exporter.get_finished_spans()
    assert span.name == "query.sql_validation"
    assert span.attributes is not None
    assert span.attributes["t2s.source_id"] == "dw_ch"
    assert span.attributes["t2s.sql.ok"] is False
    assert span.attributes["t2s.sql.issues"] == ("too_costly",)
    assert span.attributes["t2s.sql.rows_scanned"] == 5000
