"""P5.1 the L2 lane's parts: the pruned schema (tables from retrieval, columns from the catalog,
joins only from the semantic model, join keys always shown), the SQL generator on a scripted
model, the validator with a given scope, running the statement as the user, and the fact sheet
of rows without a plan under the same output guard."""

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from harness.config import load_settings
from harness.core import (
    CompiledQuery,
    FakeClock,
    FakeLlmClient,
    FakeTable,
    InMemorySourceAdapter,
    LlmRequest,
    QueryResult,
    ResultColumn,
)
from harness.query import (
    Execution,
    Executor,
    FactSheet,
    SqlGenerator,
    SqlIssue,
    SqlIssueCode,
    SqlSchema,
    SqlScope,
    SqlStatus,
    SqlValidation,
    SqlValidator,
    build_rows_fact_sheet,
    build_schema,
    describe_rows,
    unsupported,
)
from harness.query.execute import NotValidatedError
from harness.skills import load_skill, parse_pins
from testkit.contracts.compiler import principal
from testkit.generation import retrieval_for
from testkit.sqlgen import ENGINES, seed_objects

REPO = Path(__file__).resolve().parents[3]
TODAY = date(2026, 12, 2)
SKILL = load_skill(
    REPO / "skills",
    "sql-fallback-clickhouse",
    parse_pins(["sql-fallback-clickhouse@1.1.0"]),
)
QUESTION = "List the 20 most recent orders with their customer names"


SETTINGS = load_settings(REPO / ".env.test", environ={})


async def _schema(
    question: str = QUESTION,
    *,
    engines: Mapping[str, str] = ENGINES,
    max_tables: int = 6,
    max_columns: int = 40,
) -> SqlSchema | None:
    model, retrieval = await retrieval_for(question, SETTINGS.retrieval)
    return await build_schema(
        retrieval,
        model,
        await seed_objects(),
        engines=engines,
        max_tables=max_tables,
        max_columns=max_columns,
    )


# ------------------------------------------------------------------ the pruned schema


async def test_the_schema_is_the_retrieved_tables_with_the_models_joins() -> None:
    schema = await _schema()
    assert schema is not None
    assert (schema.source_id, schema.engine) == ("dw_ch", "clickhouse")
    names = [t.name for t in schema.tables]
    assert {"silver.order_summary", "silver.customer_master"} <= set(names)
    assert schema.allowed == {n.lower() for n in names}
    orders = next(t for t in schema.tables if t.name == "silver.order_summary")
    assert orders.engine.startswith("ReplacingMergeTree")
    assert orders.columns[0].name == "order_id"  # the columns the model names come first
    total = next(c for c in orders.columns if c.name == "total_amount")
    assert (total.native_type, total.note) == ("Decimal(12, 2)", "Total amount charged for orders.")
    keys = {(j.table, j.to_table, j.keys) for j in schema.joins}
    assert (
        "silver.order_summary",
        "silver.customer_master",
        (("customer_id", "customer_id"),),
    ) in keys
    for join in schema.joins:  # only joins between tables it shows
        assert {join.table.lower(), join.to_table.lower()} <= schema.allowed
    text = schema.text()
    assert "Table silver.order_summary (engine: ReplacingMergeTree(crm_loaded_at))" in text
    assert "silver.order_summary.customer_id = silver.customer_master.customer_id" in text


async def test_columns_and_tables_are_capped_but_join_keys_are_kept() -> None:
    schema = await _schema(max_columns=3, max_tables=6)
    assert schema is not None
    for table in schema.tables:
        assert len(table.columns) <= 3
    shipments = next((t for t in schema.tables if t.name == "silver.sz_shipment"), None)
    if shipments is not None:
        assert shipments.more_columns > 0
        assert "(" in schema.text()
        assert "more columns not shown" in schema.text()
    two = await _schema(max_tables=2)
    assert two is not None
    assert len(two.tables) == 2


async def test_no_schema_without_a_configured_source_or_a_table() -> None:
    assert await _schema(engines={}) is None
    assert await _schema("Which employees joined after their manager?") is None


# ------------------------------------------------------------------ the generator


def _generator(answer: str, engine: str = "clickhouse") -> tuple[SqlGenerator, FakeLlmClient]:
    llm = FakeLlmClient({"sql_generation": answer})
    return SqlGenerator(llm, {engine: SKILL}, max_tokens=1500, max_rows=10_000), llm


async def test_the_generator_follows_the_engines_skill_on_the_frontier_tier() -> None:
    schema = await _schema()
    assert schema is not None
    sql = "SELECT order_id FROM silver.order_summary AS o FINAL LIMIT 20;"
    generator, llm = _generator(json.dumps({"status": "ok", "reason": "Latest.", "sql": sql}))
    result = await generator.generate(QUESTION, schema, today=TODAY)
    assert result.status is SqlStatus.OK
    assert result.sql == sql.rstrip(";")
    assert (result.skill, result.attempts) == ("sql-fallback-clickhouse@1.1.0", 1)
    (request,) = llm.calls
    assert isinstance(request, LlmRequest)
    assert (request.tier.value, request.purpose) == ("frontier", "sql_generation")
    assert request.system == SKILL.instructions
    prompt = request.messages[0].content
    assert prompt.startswith("Today: 2026-12-02\nRow limit: 10000\nEngine: clickhouse\n")
    assert f"Question: {QUESTION}" in prompt
    assert schema.text() in prompt


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (
            json.dumps({"status": "cannot_answer", "reason": "No dates.", "sql": ""}),
            "cannot_answer",
        ),
        ("not json", "failed"),
        (json.dumps({"status": "ok", "reason": "?", "sql": " ; "}), "failed"),
    ],
)
async def test_what_the_generator_returns_when_it_writes_no_sql(answer: str, status: str) -> None:
    schema = await _schema()
    assert schema is not None
    generator, _ = _generator(answer)
    result = await generator.generate(QUESTION, schema, today=TODAY)
    assert (result.status.value, result.sql) == (status, "")
    assert result.reason


async def test_an_engine_without_a_skill_is_unsupported() -> None:
    schema = await _schema()
    assert schema is not None
    generator, llm = _generator("{}", engine="postgres")
    assert generator.engines == ["postgres"]
    assert not generator.supports("clickhouse")
    result = await generator.generate(QUESTION, schema, today=TODAY)
    assert result.status is SqlStatus.UNSUPPORTED
    assert llm.calls == []


# ------------------------------------------------------------------ validating with a scope

SCOPE = SqlScope(
    source_id="dw_ch",
    engine="clickhouse",
    allowed=frozenset({"silver.order_summary", "silver.customer_master"}),
    max_limit=20,
)
VALIDATOR = SqlValidator({"dw_ch": "harness_ro"}, {}, max_rows_scanned=1000)


@pytest.mark.parametrize(
    ("sql", "codes"),
    [
        (
            "SELECT o.order_id AS order_id FROM silver.order_summary AS o FINAL "
            "LEFT JOIN silver.customer_master AS c FINAL ON o.customer_id = c.customer_id "
            "ORDER BY o.order_date DESC LIMIT 20",
            [],
        ),
        ("SELECT * FROM silver.sz_trip LIMIT 5", [SqlIssueCode.TABLE_NOT_ALLOWED]),
        ("SELECT order_id FROM silver.order_summary LIMIT 21", [SqlIssueCode.LIMIT_TOO_HIGH]),
    ],
)
def test_the_scope_is_the_schemas_tables_and_the_row_limit(
    sql: str, codes: list[SqlIssueCode]
) -> None:
    issues = VALIDATOR.check_scope(
        CompiledQuery(engine="clickhouse", statement=sql), SCOPE, principal("harness_ro")
    )
    assert [i.code for i in issues] == codes


def test_the_scope_checks_the_engine_and_the_role() -> None:
    sql = CompiledQuery(engine="postgres", statement="SELECT 1 FROM silver.order_summary LIMIT 1")
    issues = VALIDATOR.check_scope(sql, SCOPE, principal("analyst_rw"))
    assert {i.code for i in issues} >= {SqlIssueCode.ENGINE, SqlIssueCode.ROLE_NOT_ALLOWED}


# ------------------------------------------------------------------ running and composing

ORDERS = FakeTable(
    namespace="silver",
    name="order_summary",
    columns=(("order_id", "TEXT"), ("order_date", "TEXT"), ("total_amount", "REAL")),
    rows=(("ORD-1", "2026-11-30", 1840.5), ("ORD-2", "2026-11-29", 620.0)),
)


async def test_run_sql_runs_the_validated_statement_as_the_user() -> None:
    source = InMemorySourceAdapter(
        "dw_ch", [ORDERS], clock=FakeClock(datetime(2026, 12, 2, tzinfo=UTC))
    )
    executor = Executor(None, top_n=3, max_bars=25, max_series=6, label_chars=12)  # type: ignore[arg-type]
    compiled = CompiledQuery(
        engine="memory",
        statement="SELECT order_id, total_amount FROM silver.order_summary ORDER BY order_id",
    )
    me = principal("harness_ro")
    refused = SqlValidation(issues=(SqlIssue(code=SqlIssueCode.NO_LIMIT, message="no LIMIT"),))
    with pytest.raises(NotValidatedError):
        await executor.run_sql(source, compiled, refused, me, max_rows=1, timeout_s=5)
    execution = await executor.run_sql(
        source, compiled, SqlValidation(), me, max_rows=1, timeout_s=5
    )
    assert source.executed_roles == ["harness_ro"]
    assert execution.result.rows == (("ORD-1", 1840.5),)
    assert execution.result.truncated
    assert (execution.summary.rows, execution.summary.metrics) == (1, ())
    assert execution.chart.type.value == "table"


ROWS = QueryResult(
    columns=(
        ResultColumn(name="order_id", native_type="String"),
        ResultColumn(name="order_date", native_type="Date"),
        ResultColumn(name="total_amount", native_type="Decimal(12, 2)"),
    ),
    rows=(("ORD-1", "2026-11-30", 1840.5), ("ORD-2", "2026-11-29", 620.0)),
    truncated=True,
    elapsed_ms=3,
)


def _sheet(result: QueryResult = ROWS) -> FactSheet:
    return build_rows_fact_sheet(
        "the 2 latest orders",
        describe_rows(result),
        today=TODAY,
        source_id="dw_ch",
        tables=["silver.order_summary"],
        skill="sql-fallback-clickhouse@1.1.0",
        preview_rows=20,
        grouping="international",
        currency="",
        rows_scanned=1200,
    )


def test_the_rows_fact_sheet_states_only_what_the_rows_show() -> None:
    sheet = _sheet()
    assert "Total amount ranges from 620 to 1,840.50 across the rows shown." in sheet.text
    assert "Order id | Order date | Total amount" in sheet.text
    assert "ORD-1 | " in sheet.text
    assert not unsupported(["ORD-1 totals 1,840.5; ORD-2 totals 620."], sheet)
    assert unsupported(["Orders total 2,460.5."], sheet) == ["2,460.5"]
    assert date(2026, 11, 30) in sheet.dates
    calc = sheet.calculation.body
    assert "sql-fallback-clickhouse@1.1.0" in calc
    assert "`silver.order_summary`" in calc
    assert "about 1,200 rows read" in calc
    assert any("not from certified metrics" in c for c in sheet.caveats)
    assert any("cut at the row limit" in c for c in sheet.caveats)
    assert sheet.fallback_headline == "2 rows answer this question; they are in the table below."


def test_no_rows_say_so() -> None:
    sheet = _sheet(ROWS.model_copy(update={"rows": (), "truncated": False}))
    assert sheet.fallback_headline == "No data matched this question."
    assert any("No rows matched" in c for c in sheet.caveats)


def test_an_execution_without_rows_describes_itself() -> None:
    execution = describe_rows(ROWS)
    assert isinstance(execution, Execution)
    assert execution.summary.truncated is True
