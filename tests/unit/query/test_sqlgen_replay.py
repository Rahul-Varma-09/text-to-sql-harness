"""P5.1 L2 SQL generation through the real LLM factory on replayed responses (``LLM_MODE=replay``
from .env.test; ``make record`` re-records them against the live frontier model), over the
pruned schema retrieval gives for each question. Asserts what any good answer satisfies: the
status, the tables it reads, the LIMIT the question names, and that the SQL validator passes it
with the same scope the pipeline gives it. Generation runs through the repair loop (P5.2): a
case may take a repair turn with the validator's findings, and code fixes."""

from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

from app.llm import build_llm
from harness.config import Settings
from harness.core import (
    CompiledQuery,
    FakeClock,
    InMemoryCatalogStore,
    InMemoryUsageSink,
    LlmTier,
)
from harness.observability import Tracer
from harness.query import (
    SqlGenerator,
    SqlLane,
    SqlScope,
    SqlStatus,
    SqlValidation,
    SqlValidator,
)
from harness.skills import load_skill, parse_pins
from testkit.contracts.compiler import principal
from testkit.routing import NOW
from testkit.sqlgen import CASES, TODAY, SqlCase, schema_for

REPO = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("case", CASES, ids=[c.question for c in CASES])
async def test_replayed_sql_generation(llm_settings: Settings, case: SqlCase) -> None:
    usage = InMemoryUsageSink()
    llm = build_llm(llm_settings, usage_sink=usage, clock=FakeClock(NOW), tracer=Tracer("llm"))
    skills = llm_settings.skills
    skill = load_skill(REPO / skills.dir, "sql-fallback-clickhouse", parse_pins(skills.pinned))
    query = llm_settings.query
    generator = SqlGenerator(
        llm, {"clickhouse": skill}, max_tokens=query.l2_max_tokens, max_rows=query.max_rows
    )
    lane = SqlLane(
        generator,
        InMemoryCatalogStore(),
        engines={},
        max_tables=query.l2_schema_max_tables,
        max_columns=query.l2_schema_max_columns,
        max_rows=query.max_rows,
        timeout_s=query.l2_timeout_s,
        repair_max=query.repair_max,
    )
    _, schema = await schema_for(case.question, llm_settings)
    assert schema is not None
    validator = SqlValidator({"dw_ch": "harness_ro"}, {}, max_rows_scanned=10**9)
    scope = SqlScope(
        source_id=schema.source_id,
        engine=schema.engine,
        allowed=schema.allowed,
        max_limit=query.max_rows,
    )

    async def check(sql: str) -> SqlValidation:
        compiled = CompiledQuery(engine=schema.engine, statement=sql)
        return SqlValidation(
            issues=tuple(validator.check_scope(compiled, scope, principal("harness_ro")))
        )

    written = await lane.write(case.question, schema, today=TODAY, check=check)
    result = written.generation

    assert result.status is case.status, result.reason
    assert (written.repairs, frozenset(written.fixes)) == (case.repairs, case.fixes)
    assert result.reason
    assert result.skill == "sql-fallback-clickhouse@1.1.0"
    assert [r.tier for r in usage.records] == [LlmTier.FRONTIER] * written.calls
    if case.status is not SqlStatus.OK:
        assert written.sql == ""
        return
    assert written.validation is not None
    assert written.validation.ok, written.validation.issues
    tree = sqlglot.parse_one(written.sql, read="clickhouse")
    read = {f"{t.db}.{t.name}".lower() for t in tree.find_all(exp.Table)}
    assert case.reads <= read <= schema.allowed
    if case.limit is not None:
        limit = tree.args["limit"].expression
        assert int(limit.name) == case.limit
