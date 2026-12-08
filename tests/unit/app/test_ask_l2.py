"""P5.1 the L2 lane through the streaming ask endpoint, on fakes: SQL written for the question
over the pruned schema, checked by the same validator, run on the source as the user and
answered under the same output guard; and each way it stops (turned off, nothing to read, no
skill for the engine, the model can't answer, the validator refuses)."""

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from harness.config import Settings
from harness.observability import Telemetry
from testkit.asklab import ASHA, GOOD_SQL, RECENT_ORDERS_SQL, Lab


def _ask(client: TestClient, lab: Lab, question: str, **body: Any) -> list[dict[str, Any]]:
    prefix = lab.container.settings.api
    url = f"{prefix.base_path}/{prefix.version}{lab.container.settings.routes.ask}"
    response = client.post(url, json={"question": question, **body}, headers=lab.headers())
    assert response.status_code == 200, response.text
    frames = response.text.strip().split("\n\n")
    return [json.loads(f.split("\n", 1)[1].removeprefix("data: ")) for f in frames]


def _types(events: list[dict[str, Any]]) -> list[str]:
    return [e["type"] if e["type"] != "status" else f"status:{e['stage']}" for e in events]


def _done(events: list[dict[str, Any]]) -> dict[str, Any]:
    assert events[-1]["type"] == "done"
    return events[-1]


QUESTION = "list the 20 most recent orders with their customer names"
L2 = [
    "session",
    "status:route",
    "lane",
    "status:retrieve",
    "status:query",
    "status:validate",
    "status:execute",
    "status:compose",
    "result",
    "answer",
    "done",
]


def _lab(settings: Settings, telemetry: Telemetry, **query: Any) -> Lab:
    if query:
        settings = settings.model_copy(update={"query": settings.query.model_copy(update=query)})
    lab = Lab(settings, telemetry)
    asyncio.run(lab.enable_l2())
    return lab


@pytest.fixture
def lab(settings: Settings, telemetry: Telemetry) -> Lab:
    return _lab(settings, telemetry)


@pytest.fixture
def client(lab: Lab) -> Iterator[TestClient]:
    with TestClient(create_app(container=lab.container)) as client:
        yield client


def test_an_l2_question_is_answered_from_sql_written_for_it(client: TestClient, lab: Lab) -> None:
    lab.compose = json.dumps(
        {
            "headline": "The latest order is ORD-1042, from Meera Iyer.",
            "key_findings": ["Order totals range from 620 to 1,840.5."],
            "breakdown": "",
            "trend": "",
            "follow_ups": [],
        }
    )
    events = _ask(client, lab, QUESTION)

    assert _types(events) == L2
    assert events[2]["route"] == "L2"
    assert _done(events)["outcome"] == "answered"
    statement, role, max_rows = lab.explain.executed[0]
    assert "silver.order_summary" in statement
    assert (role, max_rows) == (ASHA.db_role, lab.container.settings.query.max_rows)
    assert lab.compiler.compiled == []  # no plan, no compiler

    result = next(e for e in events if e["type"] == "result")
    assert result["query"]["statement"] == statement
    assert result["chart"]["type"] == "table"
    roles = {f["name"]: f["role"] for f in result["fields"]}
    assert roles == {
        "order_id": "dimension",
        "order_date": "dimension",
        "customer_name": "dimension",
        "total_amount": "metric",
    }
    answer = next(e for e in events if e["type"] == "answer")["answer"]
    assert answer["headline"].startswith("The latest order is ORD-1042")
    assert answer["fallback"] is False
    assert any("not from certified metrics" in c for c in answer["caveats"])
    calculation = next(s for s in answer["sections"] if s["title"] == "How this was calculated")
    assert "sql-fallback-clickhouse@1.1.0" in calculation["body"]
    assert "`silver.order_summary`" in calculation["body"]

    (call,) = [c for c in lab.llm.calls if c.purpose == "sql_generation"]
    assert call.tier.value == "frontier"
    prompt = call.messages[0].content
    assert "Table silver.order_summary" in prompt
    assert "silver.order_summary.customer_id = silver.customer_master.customer_id" in prompt


def test_an_invented_number_falls_back_to_the_template(client: TestClient, lab: Lab) -> None:
    lab.compose = json.dumps(
        {
            "headline": "Orders total 9,999.",
            "key_findings": [],
            "breakdown": "",
            "trend": "",
            "follow_ups": [],
        }
    )
    events = _ask(client, lab, QUESTION)
    answer = next(e for e in events if e["type"] == "answer")["answer"]
    assert answer["fallback"] is True
    assert "9,999" in answer["rejected"]
    assert answer["headline"] == "2 rows answer this question; they are in the table below."


def test_the_same_sql_twice_reads_from_the_result_cache(client: TestClient, lab: Lab) -> None:
    first = _ask(client, lab, QUESTION)
    again = _ask(client, lab, QUESTION, session_id=first[0]["session_id"])
    assert "cache" in _types(again)
    assert len(lab.explain.executed) == 1


def test_sql_reading_a_table_outside_the_schema_never_runs(client: TestClient, lab: Lab) -> None:
    lab.sql = json.dumps(
        {"status": "ok", "reason": "Users.", "sql": "SELECT email FROM silver.app_users LIMIT 20"}
    )
    events = _ask(client, lab, QUESTION)
    assert _types(events)[-3:] == ["status:validate", "error", "done"]
    error = events[-2]
    assert (error["stage"], error["code"]) == ("validate", "refused:table_not_allowed")
    assert _done(events)["outcome"] == "failed"
    assert lab.explain.executed == []
    calls = [c for c in lab.llm.calls if c.purpose == "sql_generation"]
    assert len(calls) == 1 + lab.container.settings.query.repair_max  # repaired, still refused
    assert "silver.app_users is not a table" in calls[-1].messages[-1].content


def test_a_refused_query_the_model_repairs_is_answered(client: TestClient, lab: Lab) -> None:
    answers = iter(
        [
            json.dumps(
                {
                    "status": "ok",
                    "reason": "Users.",
                    "sql": "SELECT * FROM silver.app_users LIMIT 5",
                }
            ),
            GOOD_SQL,
        ]
    )
    lab.sql = ""
    lab.llm._responses["sql_generation"] = lambda _: next(answers)
    events = _ask(client, lab, QUESTION)
    assert _types(events) == L2
    ((statement, _, _),) = lab.explain.executed
    assert statement == RECENT_ORDERS_SQL
    answer = next(e for e in events if e["type"] == "answer")["answer"]
    calculation = next(s for s in answer["sections"] if s["title"] == "How this was calculated")
    assert "rewritten by the model once after the validator refused it" in calculation["body"]


def test_sql_over_the_row_limit_is_fixed_in_code(client: TestClient, lab: Lab) -> None:
    limit = lab.container.settings.query.max_rows
    lab.sql = json.dumps(
        {
            "status": "ok",
            "reason": "Orders.",
            "sql": f"SELECT order_id FROM silver.order_summary LIMIT {limit + 1}",  # noqa: S608
        }
    )
    events = _ask(client, lab, QUESTION)
    assert _done(events)["outcome"] == "answered"
    ((statement, _, _),) = lab.explain.executed
    assert statement == f"SELECT order_id FROM silver.order_summary LIMIT {limit}"  # noqa: S608
    assert len([c for c in lab.llm.calls if c.purpose == "sql_generation"]) == 1
    answer = next(e for e in events if e["type"] == "answer")["answer"]
    calculation = next(s for s in answer["sections"] if s["title"] == "How this was calculated")
    assert "the row limit applied" in calculation["body"]


def test_the_model_can_say_the_tables_cannot_answer(client: TestClient, lab: Lab) -> None:
    lab.sql = json.dumps(
        {"status": "cannot_answer", "reason": "Nothing records hiring dates.", "sql": ""}
    )
    events = _ask(client, lab, QUESTION)
    assert _types(events)[-2:] == ["status:query", "done"]
    assert (_done(events)["outcome"], _done(events)["message"]) == (
        "cannot_answer",
        "Nothing records hiring dates.",
    )


def test_a_failed_generation_ends_with_a_safe_error(client: TestClient, lab: Lab) -> None:
    lab.sql = "not json"
    events = _ask(client, lab, QUESTION)
    error = events[-2]
    assert (error["type"], error["stage"], error["code"]) == ("error", "query", "failed")
    assert "not json" not in error["message"]


def test_without_a_table_to_read_it_cannot_answer(settings: Settings, telemetry: Telemetry) -> None:
    lab = Lab(settings, telemetry)  # no cards and no catalog: retrieval finds nothing
    asyncio.run(lab.enable_l2())
    lab.container.stores.catalog.__init__()  # type: ignore[misc]  # empty the catalog again
    with TestClient(create_app(container=lab.container)) as client:
        events = _ask(client, lab, QUESTION)
    assert _types(events)[-2:] == ["status:retrieve", "done"]
    assert _done(events)["outcome"] == "cannot_answer"
    assert not [c for c in lab.llm.calls if c.purpose == "sql_generation"]


def test_an_engine_without_a_skill_is_not_available(
    settings: Settings, telemetry: Telemetry
) -> None:
    lab = Lab(settings, telemetry)
    asyncio.run(lab.enable_l2())
    lane = lab.container.sql_lane
    lane.generator._skills.clear()
    with TestClient(create_app(container=lab.container)) as client:
        events = _ask(client, lab, QUESTION)
    assert _done(events)["outcome"] == "not_available"
    assert "individual records" in _done(events)["message"]


def test_l2_turned_off_is_not_available(settings: Settings, telemetry: Telemetry) -> None:
    lab = _lab(settings, telemetry, l2_enabled=False)
    with TestClient(create_app(container=lab.container)) as client:
        events = _ask(client, lab, "list the last 20 shipments with their items")
    assert _types(events) == ["session", "status:route", "lane", "done"]
    assert _done(events)["outcome"] == "not_available"
    assert "individual records" in _done(events)["message"]
