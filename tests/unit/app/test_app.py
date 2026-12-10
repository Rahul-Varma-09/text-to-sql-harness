"""The app boots from settings: routes resolve from env, config is public and secret-free,
CORS follows settings, and every request is traced."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.container import build_container
from app.factory import create_app
from app.runtime_config import main as runtime_config_main
from harness.config import Settings, load_settings
from harness.observability import SpanAttr, Telemetry

REPO_ROOT = Path(__file__).resolve().parents[3]


def _client(settings: Settings, telemetry: Telemetry) -> TestClient:
    return TestClient(create_app(container=build_container(settings, telemetry=telemetry)))


@pytest.fixture
def client(settings: Settings, telemetry: Telemetry) -> Iterator[TestClient]:
    with _client(settings, telemetry) as client:
        yield client


def test_health(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["app"], body["env"]) == ("ok", "t2s-harness-test", "dev")
    assert body["version"]


def test_routes_resolve_from_env(telemetry: Telemetry) -> None:
    settings = load_settings(
        REPO_ROOT / ".env.test",
        environ={
            "API_BASE_PATH": "/svc/data",
            "API_VERSION": "v2",
            "ROUTE_HEALTH": "/healthz",
            "ROUTE_CONFIG": "/runtime",
        },
    )
    with _client(settings, telemetry) as client:
        assert client.get("/svc/data/v2/healthz").status_code == 200
        assert client.get("/svc/data/v2/runtime").status_code == 200
        assert client.get("/api/v1/health").status_code == 404


def test_docs_follow_settings(settings: Settings, telemetry: Telemetry) -> None:
    with _client(settings, telemetry) as client:
        assert client.get("/api/v1/openapi.json").status_code == 200
        assert client.get("/api/v1/docs").status_code == 200
    off = settings.model_copy(
        update={"api": settings.api.model_copy(update={"docs_enabled": False})}
    )
    with _client(off, telemetry) as client:
        assert client.get("/api/v1/openapi.json").status_code == 404
        assert client.get("/api/v1/docs").status_code == 404


def test_runtime_config_shape(client: TestClient) -> None:
    body = client.get("/api/v1/config").json()
    assert body["api"] == {"basePath": "/api", "version": "v1", "prefix": "/api/v1"}
    assert body["routes"]["ask"] == "/ask"
    assert body["routes"]["openapi"] == "/openapi.json"
    assert body["ui"]["appTitle"] == "Ask your data"
    assert body["ui"]["features"][0] == "chat"
    assert body["ui"]["pollIntervalMs"] == 15000
    assert body["ui"]["progressPollMs"] == 50
    assert body["auth"] == {"sessionHours": 1.5, "sessionMaxHours": 24.0}


def test_runtime_config_carries_every_route_and_ui_key(
    client: TestClient, settings: Settings
) -> None:
    body = client.get("/api/v1/config").json()
    assert len(body["routes"]) == len(type(settings.routes).model_fields)
    assert len(body["ui"]) == len(type(settings.ui).model_fields)


def test_runtime_config_has_no_secrets(client: TestClient, settings: Settings) -> None:
    text = client.get("/api/v1/config").text
    assert settings.auth.pseudonym_key.get_secret_value() not in text
    assert settings.governance.token_signing_key.get_secret_value() not in text
    for forbidden in ("signing", "dsn", "api_key", "apiKey", "secret", 'password"'):
        assert forbidden not in text


def test_cors_follows_settings(client: TestClient) -> None:
    def preflight(origin: str) -> str | None:
        response = client.options(
            "/api/v1/health",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        return response.headers.get("access-control-allow-origin")

    assert preflight("http://localhost:5173") == "http://localhost:5173"
    assert preflight("https://evil.invalid") is None


def test_every_request_is_one_span(client: TestClient, spans: InMemorySpanExporter) -> None:
    client.get("/api/v1/health")
    client.get("/api/v1/nowhere")
    ok, missing = spans.get_finished_spans()
    ok_attrs, missing_attrs = dict(ok.attributes or {}), dict(missing.attributes or {})
    assert ok.name == "GET /api/v1/health"
    assert ok_attrs["http.request.method"] == "GET"
    assert ok_attrs["http.route"] == "/api/v1/health"
    assert ok_attrs["http.response.status_code"] == 200
    assert missing_attrs["http.response.status_code"] == 404
    assert "http.route" not in missing_attrs


def test_stage_spans_nest_under_the_request(
    settings: Settings, telemetry: Telemetry, spans: InMemorySpanExporter
) -> None:
    from fastapi import APIRouter

    from harness.observability import Tracer

    tracer = Tracer("query", telemetry.provider)
    probe = APIRouter()

    @probe.get("/stage")
    async def staged() -> dict[str, bool]:
        with tracer.stage("router"):
            return {"ok": True}

    app = create_app(container=build_container(settings, telemetry=telemetry))
    app.include_router(probe, prefix="/probe")
    with TestClient(app) as client:
        client.get("/probe/stage")
    stage, request = spans.get_finished_spans()
    assert stage.name == "query.router"
    assert dict(stage.attributes or {})[SpanAttr.STAGE] == "router"
    assert stage.parent is not None
    assert stage.parent.span_id == request.context.span_id


def test_no_route_escapes_the_api_prefix(client: TestClient) -> None:
    paths = [getattr(route, "path", None) for route in client.app.routes]  # type: ignore[attr-defined]
    assert all(path is None or path.startswith("/api/v1/") for path in paths)


def test_runtime_config_file_matches_endpoint(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from harness.config import get_settings

    monkeypatch.setenv("ENV_FILE", str(REPO_ROOT / ".env.test"))
    get_settings.cache_clear()
    try:
        out = tmp_path / "public" / "runtime-config.json"
        assert runtime_config_main([str(out)]) == 0
        assert json.loads(out.read_text(encoding="utf-8")) == client.get("/api/v1/config").json()
        assert runtime_config_main([]) == 2
    finally:
        get_settings.cache_clear()


def test_web_fixture_matches_the_backend(settings: Settings) -> None:
    """web/src/test/runtime-config.fixture.json is what the web tests run against; it must
    be exactly what the backend serves for .env.test. Regenerate with `make web-fixture`."""
    from app.runtime_config import build_runtime_config

    fixture = REPO_ROOT / "web" / "src" / "test" / "runtime-config.fixture.json"
    assert json.loads(fixture.read_text(encoding="utf-8")) == build_runtime_config(settings)


def test_every_ui_feature_has_a_ui_route(settings: Settings) -> None:
    from typing import get_args

    from harness.config.settings import UiFeature

    features = set(get_args(UiFeature))
    pages = {"status", "login", "account"}
    assert features | pages == set(type(settings.ui_routes).model_fields)
