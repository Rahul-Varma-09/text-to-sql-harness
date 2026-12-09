"""P10.6 S1: request bodies over API_MAX_BODY_BYTES are refused with 413 before any route
reads them, whether the size is declared (Content-Length) or the body is streamed without
one; bodies within the limit pass untouched."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from harness.config import Settings
from harness.observability import Telemetry
from testkit.asklab import Lab
from testkit.mcp import McpClient, _token, _url


@pytest.fixture
def lab(settings: Settings, telemetry: Telemetry) -> Lab:
    return Lab(settings, telemetry)


@pytest.fixture
def client(lab: Lab) -> Iterator[TestClient]:
    with TestClient(create_app(container=lab.container)) as client:
        yield client


def _limit(lab: Lab) -> int:
    return lab.container.settings.api.max_body_bytes


def test_a_declared_body_over_the_limit_is_refused(client: TestClient, lab: Lab) -> None:
    mcp = McpClient(client, _url(lab), _token(client, lab, {"query.*"}))
    padding = "x" * (_limit(lab) + 1)
    response = mcp.post({"jsonrpc": "2.0", "id": 1, "method": "ping", "pad": padding})
    assert response.status_code == 413
    assert str(_limit(lab)) in response.json()["detail"]


def test_a_streamed_body_over_the_limit_is_refused(client: TestClient, lab: Lab) -> None:
    def chunks() -> Iterator[bytes]:
        yield b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "pad": "'
        for _ in range(_limit(lab) // 65536 + 2):
            yield b"x" * 65536
        yield b'"}'

    token = _token(client, lab, {"query.*"})
    response = client.post(
        _url(lab),
        content=chunks(),  # no Content-Length: sent chunked
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_a_bad_content_length_is_refused(client: TestClient, lab: Lab) -> None:
    response = client.post(_url(lab), content=b"{}", headers={"Content-Length": "abc"})
    assert response.status_code in (400, 413)


def test_bodies_within_the_limit_pass(client: TestClient, lab: Lab) -> None:
    mcp = McpClient(client, _url(lab), _token(client, lab, {"query.*"}))
    assert mcp.request("ping")["result"] == {}
    pad = "x" * (_limit(lab) // 2)
    ok = mcp.post({"jsonrpc": "2.0", "id": 2, "method": "ping", "pad": pad})
    assert ok.status_code == 200
