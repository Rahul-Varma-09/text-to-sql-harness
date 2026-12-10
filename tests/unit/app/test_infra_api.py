"""The Infra page's probes (app/infra.py) and GET admin/infra: one card per component this
deployment uses, built from settings; LLM servers asked for their models; admins only."""

from collections.abc import Iterator
from typing import Any

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.container import Container, build_container
from app.factory import create_app
from app.infra import build_infra_monitor
from harness.config import Settings
from harness.core import Role
from harness.infra import InfraReport
from harness.observability import Telemetry

PASSWORD = "correct horse battery"


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry)


def _states(report: InfraReport) -> dict[str, str]:
    return {c.key: c.state for c in report.components}


def _monitor(container: Container, settings: Settings, transport: Any = None) -> Any:
    return build_infra_monitor(
        settings,
        clock=container.clock,
        stores=container.stores,
        vectors=container.vectors,
        cache=container.cache,
        sources=container.sources,
        producer=None,
        transport=transport,
    )


async def test_the_test_deployment_reports_every_component(container: Container) -> None:
    report = await container.infra_monitor().check()
    assert _states(report) == {
        "metadata": "up",
        "source:dw_ch": "up",
        "vectors": "up",
        "cache": "up",
        "cube": "not_configured",
        "llm:small": "not_probed",
        "llm:frontier": "not_probed",
        "broker": "not_configured",
        "workers": "not_configured",
    }
    by_key = {c.key: c for c in report.components}
    assert by_key["metadata"].detail == "in memory (lost on restart)"
    assert by_key["metadata"].required
    assert not by_key["cache"].required
    assert "LLM_MODE=replay" in by_key["llm:small"].detail
    assert "CELERY_BROKER_URL is empty" in by_key["broker"].detail


def _local_llm(settings: Settings, **llm: object) -> Settings:
    changes: dict[str, object] = {
        "mode": "live",
        "small_adapter": "openai_compat",
        "small_model": "qwen2.5-7b-instruct",
        "small_base_url": "http://llm.test:8081/v1",
        "frontier_adapter": "anthropic",
        "frontier_model": "claude-sonnet-5-5",
        "api_key": SecretStr("anthropic-key"),
        "local_api_key": SecretStr("local-key"),
    }
    return settings.model_copy(update={"llm": settings.llm.model_copy(update=changes | llm)})


async def test_an_on_prem_llm_is_asked_for_its_models(
    container: Container, settings: Settings
) -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"object": "list", "data": [{"id": "qwen2.5-7b-instruct"}]})

    report = await _monitor(container, _local_llm(settings), httpx.MockTransport(server)).check()
    by_key = {c.key: c for c in report.components}
    small = by_key["llm:small"]
    assert (small.state, small.target) == ("up", "llm.test:8081")
    assert small.detail == "serving qwen2.5-7b-instruct"
    assert str(seen[0].url) == "http://llm.test:8081/v1/models"
    assert seen[0].headers["Authorization"] == "Bearer local-key"
    frontier = by_key["llm:frontier"]
    assert frontier.state == "not_probed"
    assert "Anthropic API" in frontier.detail


async def test_a_model_the_server_doesnt_serve_is_pointed_out(
    container: Container, settings: Settings
) -> None:
    transport = httpx.MockTransport(
        lambda r: httpx.Response(200, json={"data": [{"id": "llama-3.1-8b"}]})
    )
    report = await _monitor(container, _local_llm(settings), transport).check()
    small = next(c for c in report.components if c.key == "llm:small")
    assert small.detail == "serving llama-3.1-8b; qwen2.5-7b-instruct isn't among them"


async def test_an_llm_server_that_refuses_is_down_without_leaking_its_key(
    container: Container, settings: Settings
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused local-key", request=request)

    report = await _monitor(container, _local_llm(settings), httpx.MockTransport(refuse)).check()
    small = next(c for c in report.components if c.key == "llm:small")
    assert small.state == "down"
    assert "local-key" not in small.detail
    assert small.detail.startswith("ConnectError")


def _with_cube(settings: Settings) -> Settings:
    cube = settings.cube.model_copy(
        update={
            "api_url": "http://cube.test:4000",
            "api_secret": SecretStr("cube-secret-for-the-infra-probe-test"),
        }
    )
    return settings.model_copy(update={"cube": cube})


async def test_cube_is_asked_for_its_model_under_a_signed_role(
    container: Container, settings: Settings
) -> None:
    seen: list[httpx.Request] = []

    def cube(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/livez":
            return httpx.Response(200, json={"health": "HEALTH"})
        return httpx.Response(200, json={"cubes": [{"name": "orders"}, {"name": "shipments"}]})

    report = await _monitor(container, _with_cube(settings), httpx.MockTransport(cube)).check()
    status = next(c for c in report.components if c.key == "cube")
    role = settings.auth.default_db_role
    assert (status.state, status.target) == ("up", "cube.test:4000")
    assert status.detail == f"model loaded for role {role}: 2 cubes"
    live, meta = seen
    assert str(live.url) == "http://cube.test:4000/livez"
    assert str(meta.url) == f"http://cube.test:4000{settings.cube.api_path}/meta"
    claims = jwt.decode(
        meta.headers["Authorization"], "cube-secret-for-the-infra-probe-test", algorithms=["HS256"]
    )
    assert (claims["db_role"], claims["groups"]) == (role, ["all_domains"])
    assert "cube-secret-for-the-infra-probe-test" not in status.detail


async def test_cube_refusing_the_role_is_down(container: Container, settings: Settings) -> None:
    def cube(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/livez":
            return httpx.Response(200, json={"health": "HEALTH"})
        return httpx.Response(500, json={"error": "the request names no known database role"})

    report = await _monitor(container, _with_cube(settings), httpx.MockTransport(cube)).check()
    status = next(c for c in report.components if c.key == "cube")
    assert status.state == "down"
    assert "500" in status.detail


# ------------------------------------------------------------------ over HTTP


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


def _headers(client: TestClient, container: Container, name: str, *roles: Role) -> dict[str, str]:
    email = f"{name}@example.in"
    portal = client.portal
    assert portal is not None
    portal.call(
        lambda: container.auth.create_user(
            email=email, display_name=name, password=PASSWORD, roles=frozenset(roles)
        )
    )
    pair = portal.call(lambda: container.auth.login(email, PASSWORD, client=email))
    return {"Authorization": f"Bearer {pair.access_token}"}


def test_admins_get_the_report_and_no_one_else(
    client: TestClient, container: Container, settings: Settings
) -> None:
    url = f"{settings.api.base_path}/{settings.api.version}{settings.routes.admin}/infra"
    admin = _headers(client, container, "ada", Role.ADMIN)
    response = client.get(url, headers=admin)
    assert response.status_code == 200
    body = response.json()
    assert body["timeout_s"] == settings.infra.probe_timeout_s
    assert {c["key"] for c in body["components"]} >= {"metadata", "source:dw_ch", "vectors"}
    analyst = _headers(client, container, "asha", Role.ANALYST)
    assert client.get(url, headers=analyst).status_code == 403
    assert client.get(url).status_code == 401
