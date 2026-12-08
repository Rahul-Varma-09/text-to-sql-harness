"""P5.2 the repair loop for L2's SQL: known-broken queries fixed in code without a model turn
(the phase gate, from ``fixtures/sql_repairs.yaml``), then what code can't fix going back to
the model with the validator's findings, at most ``QUERY_REPAIR_MAX`` times."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from harness.core import FakeLlmClient, InMemoryCatalogStore, LlmRequest
from harness.query import (
    SqlGenerator,
    SqlIssue,
    SqlIssueCode,
    SqlLane,
    SqlSchema,
    SqlStatus,
    SqlTable,
    SqlValidation,
    check_statement,
    fix_sql,
    repairable,
)
from harness.query.sqlgen import SqlColumn
from harness.skills import load_skill, parse_pins

REPO = Path(__file__).resolve().parents[3]
FIXTURES = yaml.safe_load((Path(__file__).parent / "fixtures" / "sql_repairs.yaml").read_text())
TABLES: dict[str, str] = FIXTURES["tables"]
MAX_LIMIT: int = FIXTURES["max_limit"]
ALLOWED = frozenset(name.lower() for name in TABLES)
SKILL = load_skill(
    REPO / "skills", "sql-fallback-clickhouse", parse_pins(["sql-fallback-clickhouse@1.1.0"])
)
TODAY = date(2026, 12, 2)


def _static(sql: str) -> list[str]:
    issues = check_statement(sql, "clickhouse", allowed=ALLOWED, max_limit=MAX_LIMIT)
    return [i.code.value for i in issues]


@pytest.mark.parametrize("case", FIXTURES["cases"], ids=[c["name"] for c in FIXTURES["cases"]])
def test_known_broken_queries_are_fixed_in_code(case: dict[str, Any]) -> None:
    fixed = fix_sql(case["broken"], "clickhouse", tables=TABLES, max_limit=MAX_LIMIT)
    assert list(fixed.applied) == case["fixes"]
    assert fixed.sql == case["fixed"]
    assert _static(fixed.sql) == []
    again = fix_sql(fixed.sql, "clickhouse", tables=TABLES, max_limit=MAX_LIMIT)
    assert not again.changed  # a fixed statement stays as it is


@pytest.mark.parametrize(
    "case", FIXTURES["for_the_model"], ids=[c["sql"] for c in FIXTURES["for_the_model"]]
)
def test_what_code_cannot_fix_is_left_as_it_is(case: dict[str, Any]) -> None:
    fixed = fix_sql(case["sql"], "clickhouse", tables=TABLES, max_limit=MAX_LIMIT)
    assert not fixed.changed
    assert _static(fixed.sql) == case["codes"]


def test_other_engines_get_no_final_and_unparsable_sql_is_untouched() -> None:
    sql = "SELECT order_id FROM silver.order_summary LIMIT 5"
    assert not fix_sql(sql, "memory", tables=TABLES, max_limit=MAX_LIMIT).changed
    assert not fix_sql("SELECT FROM WHERE", "clickhouse", tables=TABLES, max_limit=5).changed
    assert not fix_sql(sql, "mongodb", tables=TABLES, max_limit=MAX_LIMIT).changed


def test_role_and_engine_issues_are_not_repairable() -> None:
    def issue(code: SqlIssueCode) -> SqlIssue:
        return SqlIssue(code=code, message="x")

    assert repairable([issue(SqlIssueCode.TABLE_NOT_ALLOWED), issue(SqlIssueCode.TOO_COSTLY)])
    for code in (SqlIssueCode.NO_ROLE, SqlIssueCode.ROLE_NOT_ALLOWED, SqlIssueCode.ENGINE):
        assert not repairable([issue(code)])


# ------------------------------------------------------------------ the loop

SCHEMA = SqlSchema(
    source_id="dw_ch",
    engine="clickhouse",
    tables=tuple(
        SqlTable(
            name=name, engine=engine, columns=(SqlColumn(name="order_id", native_type="String"),)
        )
        for name, engine in TABLES.items()
    ),
)


def _answer(sql: str) -> str:
    return json.dumps({"status": "ok", "reason": "Orders.", "sql": sql})


class Script:
    """The model's answers in turn; each request kept."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)

    def __call__(self, request: LlmRequest) -> str:
        return self.answers.pop(0)


class Checker:
    """The validator: the static checks, then a scripted EXPLAIN outcome per statement."""

    def __init__(self, explain: dict[str, SqlIssue] | None = None) -> None:
        self.explain = explain or {}
        self.checked: list[str] = []

    async def __call__(self, sql: str) -> SqlValidation:
        self.checked.append(sql)
        issues = check_statement(sql, "clickhouse", allowed=ALLOWED, max_limit=MAX_LIMIT)
        if not issues and sql in self.explain:
            issues = [self.explain[sql]]
        return SqlValidation(issues=tuple(issues), rows_scanned=None if issues else 10)


def _lane(script: Script, repair_max: int = 2) -> tuple[SqlLane, FakeLlmClient]:
    llm = FakeLlmClient({"sql_generation": script})
    generator = SqlGenerator(llm, {"clickhouse": SKILL}, max_tokens=1500, max_rows=MAX_LIMIT)
    lane = SqlLane(
        generator,
        InMemoryCatalogStore(),
        engines={"dw_ch": "clickhouse"},
        max_tables=6,
        max_columns=40,
        max_rows=MAX_LIMIT,
        timeout_s=5,
        repair_max=repair_max,
    )
    return lane, llm


@pytest.mark.parametrize("case", FIXTURES["cases"], ids=[c["name"] for c in FIXTURES["cases"]])
async def test_the_loop_fixes_known_broken_queries_without_another_model_turn(
    case: dict[str, Any],
) -> None:
    lane, llm = _lane(Script(_answer(case["broken"])))
    checker = Checker()
    written = await lane.write("orders", SCHEMA, today=TODAY, check=checker)
    assert written.validation is not None
    assert written.validation.ok
    assert (written.sql, written.calls, list(written.fixes)) == (case["fixed"], 1, case["fixes"])
    assert len(llm.calls) == 1
    assert checker.checked == [case["fixed"]]  # only the fixed statement is checked


async def test_what_code_cannot_fix_goes_back_to_the_model() -> None:
    bad = "SELECT * FROM silver.app_users LIMIT 5"
    good = "SELECT order_id FROM silver.order_summary AS o FINAL LIMIT 5"
    lane, llm = _lane(Script(_answer(bad), _answer(good)))
    written = await lane.write("orders", SCHEMA, today=TODAY, check=Checker())
    assert written.validation is not None
    assert written.validation.ok
    assert (written.sql, written.calls, written.repairs) == (good, 2, 1)
    first, second = llm.calls
    assert len(first.messages) == 1
    assert [m.role for m in second.messages] == ["user", "assistant", "user"]
    assert second.messages[1].content == _answer(bad)  # its own answer, as it wrote it
    repair = second.messages[2].content
    assert bad in repair
    assert "table_not_allowed: silver.app_users is not a table this question may read" in repair


async def test_the_databases_error_reaches_the_model() -> None:
    sql = "SELECT order_total FROM silver.order_summary AS o FINAL LIMIT 5"
    good = "SELECT order_id FROM silver.order_summary AS o FINAL LIMIT 5"
    explain = SqlIssue(
        code=SqlIssueCode.EXPLAIN_FAILED,
        message="the source could not estimate the query's cost",
        detail="Code: 47. Unknown expression identifier `order_total`",
    )
    lane, llm = _lane(Script(_answer(sql), _answer(good)))
    written = await lane.write("orders", SCHEMA, today=TODAY, check=Checker({sql: explain}))
    assert written.validation is not None
    assert written.validation.ok
    assert "Unknown expression identifier `order_total`" in llm.calls[1].messages[2].content


async def test_repairs_stop_after_repair_max_turns() -> None:
    bad = _answer("SELECT * FROM silver.app_users LIMIT 5")
    lane, llm = _lane(Script(bad, bad, bad, bad), repair_max=2)
    written = await lane.write("orders", SCHEMA, today=TODAY, check=Checker())
    assert written.validation is not None
    assert not written.validation.ok
    assert written.calls == 3
    assert len(llm.calls) == 3
    none, _ = _lane(Script(bad), repair_max=0)
    once = await none.write("orders", SCHEMA, today=TODAY, check=Checker())
    assert once.calls == 1


async def test_a_role_problem_gets_no_repair_turn() -> None:
    lane, llm = _lane(Script(_answer("SELECT order_id FROM silver.order_summary FINAL LIMIT 5")))

    async def no_role(sql: str) -> SqlValidation:
        return SqlValidation(issues=(SqlIssue(code=SqlIssueCode.NO_ROLE, message="no role"),))

    written = await lane.write("orders", SCHEMA, today=TODAY, check=no_role)
    assert written.validation is not None
    assert not written.validation.ok
    assert len(llm.calls) == 1


async def test_the_model_may_give_up_during_a_repair() -> None:
    lane, _ = _lane(
        Script(
            _answer("SELECT * FROM silver.app_users LIMIT 5"),
            json.dumps({"status": "cannot_answer", "reason": "No user table.", "sql": ""}),
        )
    )
    written = await lane.write("orders", SCHEMA, today=TODAY, check=Checker())
    assert written.generation.status is SqlStatus.CANNOT_ANSWER
    assert (written.validation, written.sql, written.calls) == (None, "", 2)
