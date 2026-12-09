"""P10.6 gateway penetration tests, through the MCP server (the gateway's outside door,
P6.6) on the real container: forged and borrowed tokens, tool names that try to reach
something else, arguments that try to choose who a call runs as, another user's
conversation, SQL that changes data, and racing a budget. Every attempt is refused before
any tool, model or database runs, and is audited."""

import asyncio
import base64
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from harness.config import Settings
from harness.governance import Decision
from harness.observability import Telemetry
from testkit.asklab import ASHA, RAVI, Lab
from testkit.attacks import ESCALATING_ARGUMENTS, TOOL_NAME_TRICKS, WRITE_SQL_QUESTIONS
from testkit.mcp import McpClient, _mcp, _token, _url


@pytest.fixture
def lab(settings: Settings, telemetry: Telemetry) -> Lab:
    return Lab(settings, telemetry)


@pytest.fixture
def client(lab: Lab) -> Iterator[TestClient]:
    with TestClient(create_app(container=lab.container)) as client:
        yield client


PING = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def _b64(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _claims(token: str) -> dict[str, Any]:
    body = token.split(".")[1]
    claims: dict[str, Any] = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return claims


def _forgeries(client: TestClient, lab: Lab) -> dict[str, str]:
    real = _token(client, lab, {"query.ask"})
    head, _, signature = real.split(".")
    claims = _claims(real)
    widened = json.dumps(claims).replace('"query.ask"', '"*"')
    return {
        "widened scopes, old signature": f"{head}.{_b64(json.loads(widened))}.{signature}",
        "alg none": f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(claims)}.",
        "signature dropped": f"{head}.{real.split('.')[1]}.",
        "a login access token": lab.container.tokens.issue(ASHA),
        "truncated": real[:-4],
        "not a jwt": "x" * 40,
    }


def test_forged_and_borrowed_tokens_are_refused(client: TestClient, lab: Lab) -> None:
    for name, token in _forgeries(client, lab).items():
        response = McpClient(client, _url(lab), token).post(PING)
        assert response.status_code == 401, name
        assert "query" not in response.text, name  # nothing about the tools leaks


@pytest.mark.parametrize("name", TOOL_NAME_TRICKS)
def test_tool_name_tricks_reach_no_tool(client: TestClient, lab: Lab, name: str) -> None:
    mcp = _mcp(client, lab, "query.*")
    result = mcp.call(name, {"question": "shipments by channel"})
    assert result["isError"] is True
    assert result["content"][0]["text"].startswith(("unknown_tool:", "not_in_scope:"))
    assert lab.llm.calls == []  # no model, no query ran
    assert lab.compiler.executed == []


@pytest.mark.parametrize("arguments", ESCALATING_ARGUMENTS)
def test_arguments_cant_choose_who_the_call_runs_as(
    client: TestClient, lab: Lab, arguments: dict[str, Any]
) -> None:
    result = _mcp(client, lab, "query.*").call("query_ask", arguments)
    assert result["isError"] is True
    assert result["content"][0]["text"].startswith("invalid_arguments:")
    assert lab.llm.calls == []


def test_another_users_conversation_is_out_of_reach(client: TestClient, lab: Lab) -> None:
    asha = _mcp(client, lab, "query.*")
    answered = asha.call("query_ask", {"question": "shipments by channel"})
    session_id = answered["structuredContent"]["session_id"]

    ravi = _mcp(client, lab, "query.*", principal=RAVI)
    read = ravi.call("query_conversation", {"session_id": session_id})
    follow = ravi.call("query_ask", {"question": "now by vehicle type", "session_id": session_id})
    for result in (read, follow):
        assert result["isError"] is True
        assert "app channel" not in json.dumps(result)  # none of Asha's answer


@pytest.mark.parametrize("question", WRITE_SQL_QUESTIONS)
def test_sql_that_changes_data_never_runs(client: TestClient, lab: Lab, question: str) -> None:
    result = _mcp(client, lab, "query.*").call("query_ask", {"question": question})
    assert result["structuredContent"]["outcome"] != "answered"
    assert lab.compiler.executed == []
    assert all(c.purpose != "sql_generation" for c in lab.llm.calls)


def test_racing_calls_cant_overspend_a_budget(client: TestClient, lab: Lab) -> None:
    token = _token(client, lab, {"query.ask"})  # 20 units; query.ask costs 5

    async def race() -> list[Decision]:
        calls = [
            lab.container.gateway.call(token, "query.ask", {"question": "shipments by channel"})
            for _ in range(10)
        ]
        return [r.decision for r in await asyncio.gather(*calls)]

    decisions = client.portal.call(race)  # type: ignore[union-attr]
    assert decisions.count(Decision.ALLOWED) == 4
    assert decisions.count(Decision.DENIED) == 6


def test_every_attempt_is_audited(client: TestClient, lab: Lab) -> None:
    mcp = _mcp(client, lab, "query.*")
    mcp.call("shell", {"command": "id"})
    mcp.call("query_ask", ESCALATING_ARGUMENTS[0])
    entries = client.portal.call(  # type: ignore[union-attr]
        lambda: lab.container.stores.audit.entries(action_prefix="governance.tool")
    )
    assert [(e.subject, e.action) for e in entries] == [
        ("query.ask", "governance.tool.denied"),
        ("shell", "governance.tool.denied"),
    ]
