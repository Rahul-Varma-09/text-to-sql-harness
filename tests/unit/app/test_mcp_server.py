"""P6.6 the MCP server at ROUTE_MCP, end to end on fakes: an in-process MCP client (JSON-RPC
over streamable HTTP) authenticates with a capability token, lists the tools that token may
call and calls them through the gateway, so every check, approval and audit entry applies."""

import dataclasses
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.routers.mcp import PROTOCOL_VERSIONS, NameCollisionError, mcp_name, published_names
from harness.config import Settings
from harness.core import Role
from harness.governance import BUILTIN_SPECS, CapabilityRegistry, Tool
from harness.observability import Telemetry
from testkit.asklab import ASHA, Lab
from testkit.mcp import _mcp, _url


@pytest.fixture
def lab(settings: Settings, telemetry: Telemetry) -> Lab:
    return Lab(settings, telemetry)


@pytest.fixture
def client(lab: Lab) -> Iterator[TestClient]:
    with TestClient(create_app(container=lab.container)) as client:
        yield client


def test_a_session_opens_lists_and_calls(client: TestClient, lab: Lab) -> None:
    mcp = _mcp(client, lab, "query.*")
    hello = mcp.request(
        "initialize",
        {
            "protocolVersion": PROTOCOL_VERSIONS[-1],
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    )
    assert (
        hello["result"]["protocolVersion"] == PROTOCOL_VERSIONS[-1]
    )  # the client's, when spoken here
    assert hello["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert hello["result"]["serverInfo"]["name"] == lab.container.settings.app.name
    assert mcp.post({"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert mcp.request("ping")["result"] == {}

    tools = mcp.request("tools/list")["result"]["tools"]
    assert sorted(t["name"] for t in tools) == ["query_ask", "query_conversation"]
    ask = next(t for t in tools if t["name"] == "query_ask")
    assert ask["inputSchema"]["required"] == ["question"]
    assert "outcome" in ask["outputSchema"]["properties"]
    assert ask["annotations"]["readOnlyHint"] is True

    answered = mcp.call("query_ask", {"question": "shipments by channel"})
    assert answered["isError"] is False
    assert (
        answered["structuredContent"]["headline"] == "The app channel carries the most shipments."
    )
    assert answered["structuredContent"]["rows"] == [["app", 120], ["web", 45]]
    assert "app channel" in answered["content"][0]["text"]


def test_an_unknown_protocol_version_gets_the_latest(client: TestClient, lab: Lab) -> None:
    hello = _mcp(client, lab, "query.*").request("initialize", {"protocolVersion": "1999-01-01"})
    assert hello["result"]["protocolVersion"] == PROTOCOL_VERSIONS[0]


def test_calls_go_through_the_gateway_and_are_audited(client: TestClient, lab: Lab) -> None:
    mcp = _mcp(client, lab, "query.*")
    out_of_scope = mcp.call("semantic_search", {"text": "revenue"})
    assert out_of_scope["isError"] is True
    assert out_of_scope["content"][0]["text"].startswith("not_in_scope:")
    shell = mcp.call("shell", {"command": "rm -rf /"})  # no such tool: refused and audited
    assert shell["content"][0]["text"].startswith("unknown_tool:")
    bad = mcp.call("query_ask", {"question": ""})
    assert bad["content"][0]["text"].startswith("invalid_arguments:")
    assert "question" in bad["content"][0]["text"]

    entries = client.portal.call(  # type: ignore[union-attr]
        lambda: lab.container.stores.audit.entries(action_prefix="governance.tool")
    )
    assert [e.subject for e in entries] == ["query.ask", "shell", "semantic.search"]  # newest first


def test_a_tool_that_needs_approval_is_held(client: TestClient, lab: Lab) -> None:
    analyst = ASHA.model_copy(update={"roles": frozenset({Role.ANALYST})})
    mcp = _mcp(client, lab, "insights.send_digest", principal=analyst)
    tools = mcp.request("tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["insights_send_digest"]
    assert "approves" in tools[0]["description"]
    assert tools[0]["annotations"]["openWorldHint"] is True
    held = mcp.call(
        "insights_send_digest",
        {
            "finding_ids": ["0b6c8f6e-3f1d-4c7a-9d55-2f1e8a7c4b10"],
            "recipients": ["sales-head@example.com"],
            "domain": "sales",
        },
    )
    assert held["isError"] is False
    assert "waiting for a person to approve" in held["content"][0]["text"]


def test_the_tool_list_is_what_the_token_may_call(client: TestClient, lab: Lab) -> None:
    # a viewer holding every scope still sees only the tools a viewer may call
    everything = {s.name for s in BUILTIN_SPECS}
    tools = _mcp(client, lab, *everything).request("tools/list")["result"]["tools"]
    names = {t["name"] for t in tools}
    allowed = {mcp_name(s.name) for s in BUILTIN_SPECS if Role.VIEWER in s.roles}
    assert names == allowed
    assert "insights_send_digest" not in names


def test_requests_without_a_usable_token_are_refused(client: TestClient, lab: Lab) -> None:
    url = _url(lab)
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    missing = client.post(url, json=ping)
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"].startswith("Bearer")
    forged = client.post(url, json=ping, headers={"Authorization": "Bearer not-a-token"})
    assert forged.status_code == 401

    mcp = _mcp(client, lab, "query.*")
    claims = client.portal.call(lambda: lab.container.tool_tokens.verify(mcp.token))  # type: ignore[union-attr]
    client.portal.call(  # type: ignore[union-attr]
        lambda: lab.container.tool_tokens.revoke(claims.token_id, by=ASHA, reason="test")
    )
    revoked = mcp.post(ping)
    assert revoked.status_code == 401
    assert "revoked" in revoked.json()["detail"]


def test_protocol_errors(client: TestClient, lab: Lab) -> None:
    mcp = _mcp(client, lab, "query.*")
    assert mcp.request("resources/list")["error"]["code"] == -32601
    assert mcp.request("tools/call", {"arguments": {}})["error"]["code"] == -32602
    batch = mcp.post([{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert (batch.status_code, batch.json()["error"]["code"]) == (400, -32600)
    not_rpc = mcp.post({"id": 1, "method": "ping"})
    assert not_rpc.json()["error"]["code"] == -32600
    assert client.get(_url(lab)).status_code == 405  # no server-initiated stream
    assert client.delete(_url(lab)).status_code == 405  # no session to end
    foreign = mcp.post({"jsonrpc": "2.0", "id": 9, "method": "ping"}, Origin="https://evil.example")
    assert foreign.status_code == 403


def test_tool_names_are_published_without_dots() -> None:
    registry = CapabilityRegistry()
    for spec in BUILTIN_SPECS:
        registry.register(Tool(spec, _never))
    names = published_names(registry)
    assert names["query_ask"] == "query.ask"
    assert all("." not in n for n in names)

    clash = CapabilityRegistry()
    ask = next(s for s in BUILTIN_SPECS if s.name == "query.ask")
    clash.register(Tool(ask, _never))
    clash.register(Tool(dataclasses.replace(ask, name="query_ask.x"), _never))
    clash.register(Tool(dataclasses.replace(ask, name="query.ask_x"), _never))
    with pytest.raises(NameCollisionError):
        published_names(clash)


async def _never(*_: Any) -> Any:
    raise AssertionError("not called")
