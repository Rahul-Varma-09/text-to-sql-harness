"""The MCP client side for tests (P6.6): the server's URL, a capability token issued in the
lab, and a client that speaks the protocol as a harness would. Shared by the MCP server tests,
the security suites and the body-limit tests."""

from typing import Any

from fastapi.testclient import TestClient

from testkit.asklab import ASHA, Lab


def _url(lab: Lab) -> str:
    s = lab.container.settings
    return f"{s.api.base_path}/{s.api.version}{s.routes.mcp}"


def _token(client: TestClient, lab: Lab, scopes: set[str], **kwargs: Any) -> str:
    principal = kwargs.pop("principal", ASHA)

    async def issue() -> str:
        issued = await lab.container.tool_tokens.issue(
            principal, frozenset(scopes), budget_units=20, by=principal, ttl_s=300, **kwargs
        )
        return issued.token

    return client.portal.call(issue)  # type: ignore[union-attr]


class McpClient:
    """The client side of the protocol, as a harness would speak it."""

    def __init__(self, client: TestClient, url: str, token: str) -> None:
        self.client, self.url, self.token = client, url, token
        self.next_id = 0

    def post(self, message: Any, **headers: str) -> Any:
        return self.client.post(
            self.url,
            json=message,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json, text/event-stream",
                **headers,
            },
        )

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.next_id += 1
        response = self.post(
            {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}}
        )
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        assert body["id"] == self.next_id
        return body

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        body = self.request("tools/call", {"name": name, "arguments": arguments})
        result: dict[str, Any] = body["result"]
        return result


def _mcp(client: TestClient, lab: Lab, *scopes: str, **kwargs: Any) -> McpClient:
    return McpClient(client, _url(lab), _token(client, lab, set(scopes), **kwargs))
