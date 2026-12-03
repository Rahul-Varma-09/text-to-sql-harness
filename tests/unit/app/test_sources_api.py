"""Sources over HTTP: role guard, registration, connection tests, and no secret in any
response."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings, SourceSettings
from harness.core import ConnectionCheck, FakeClock, Role, SourceAdapter
from harness.observability import Telemetry

PASSWORD = "Sup3r-s3cret-pw"
LOGIN = f"harness_ro:{PASSWORD}@ch.internal:8123"
SOURCES = "/api/v1/sources"


class _Failing:
    async def test_connection(self) -> ConnectionCheck:
        raise ConnectionError(f"refused by {LOGIN} (password {PASSWORD})")


def _factory(source_id: str, settings: SourceSettings) -> SourceAdapter:
    return _Failing()  # type: ignore[return-value]


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    with_secret = settings.model_copy(
        update={
            "sources": {
                "dw_ch": settings.sources["dw_ch"].model_copy(
                    update={
                        "adapter": "clickhouse",
                        "host": "ch.internal",
                        "port": 8123,
                        "user": "harness_ro",
                        "password": SecretStr(PASSWORD),
                        "database": ("silver", "bronze"),
                    }
                )
            }
        }
    )
    return build_container(
        with_secret,
        telemetry=telemetry,
        clock=FakeClock(datetime(2026, 12, 1, tzinfo=UTC)),
        source_adapters=_factory,
    )


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


async def _token(container: Container, *roles: Role) -> dict[str, str]:
    email = f"{roles[0].value}@example.in"
    await container.auth.create_user(
        email=email, display_name="X", password="correct horse battery", roles=frozenset(roles)
    )
    pair = await container.auth.login(email, "correct horse battery", client=email)
    return {"Authorization": f"Bearer {pair.access_token}"}


async def test_only_engineers_and_admins(client: TestClient, container: Container) -> None:
    assert client.get(SOURCES).status_code == 401
    viewer = await _token(container, Role.VIEWER)
    assert client.get(SOURCES, headers=viewer).status_code == 403
    engineer = await _token(container, Role.DATA_ENGINEER)
    assert client.get(SOURCES, headers=engineer).status_code == 200


async def test_register_test_and_never_echo_secrets(
    client: TestClient, container: Container
) -> None:
    headers = await _token(container, Role.DATA_ENGINEER)
    bodies = []

    listed = client.get(SOURCES, headers=headers)
    bodies.append(listed.text)
    (view,) = listed.json()
    assert (view["host"], view["port"], view["user"], view["database"]) == (
        "ch.internal",
        8123,
        "harness_ro",
        ["silver", "bronze"],
    )
    assert "password" not in view

    registered = client.post(
        SOURCES, headers=headers, json={"source_id": "dw_ch", "display_name": "Warehouse"}
    )
    bodies.append(registered.text)
    assert registered.status_code == 200
    assert registered.json()["registered"] is True

    detail = client.get(f"{SOURCES}/dw_ch", headers=headers)
    bodies.append(detail.text)

    tested = client.post(f"{SOURCES}/dw_ch/test", headers=headers)
    bodies.append(tested.text)
    assert tested.json()["ok"] is False
    assert tested.json()["detail"] == (
        "ConnectionError: refused by harness_ro:***@ch.internal:8123 (password ***)"
    )

    for body in bodies:
        assert PASSWORD not in body
        assert LOGIN not in body


async def test_validation(client: TestClient, container: Container) -> None:
    headers = await _token(container, Role.ADMIN)
    unknown = client.post(
        SOURCES, headers=headers, json={"source_id": "ops_pg", "display_name": "Core"}
    )
    assert unknown.status_code == 404
    assert "SOURCE__OPS_PG__ADAPTER" in unknown.json()["detail"]
    invalid = [
        {"source_id": "dw_ch", "display_name": ""},
        {"source_id": "dw_ch"},
        {"source_id": "dw_ch", "display_name": "S", "password": "x"},  # connection: env only
    ]
    for bad in invalid:
        assert client.post(SOURCES, headers=headers, json=bad).status_code == 422
    assert client.post(f"{SOURCES}/nope/test", headers=headers).status_code == 404
    assert client.get(f"{SOURCES}/nope", headers=headers).status_code == 404


def test_the_memory_adapter_is_installed() -> None:
    from app.sources import available_source_adapters

    assert "memory" in available_source_adapters()


async def test_unknown_adapter_is_a_failed_test_not_a_crash(
    settings: Settings, telemetry: Telemetry
) -> None:
    configured = settings.model_copy(
        update={
            "sources": {"dw_ch": settings.sources["dw_ch"].model_copy(update={"adapter": "nosuch"})}
        }
    )
    container = build_container(configured, telemetry=telemetry)
    with TestClient(create_app(container=container)) as client:
        headers = await _token(container, Role.ADMIN)
        result = client.post(f"{SOURCES}/dw_ch/test", headers=headers).json()
    assert result["ok"] is False
    assert "SOURCE__DW_CH__ADAPTER=nosuch is not installed" in result["detail"]


async def test_ingestion_run_endpoint_runs_inline_without_a_broker(
    settings: Settings, telemetry: Telemetry, monkeypatch: pytest.MonkeyPatch
) -> None:
    refreshed: list[str] = []

    async def semantic_changed(self: Container) -> None:
        refreshed.append("after the run")

    monkeypatch.setattr(Container, "semantic_changed", semantic_changed)
    container = build_container(settings, telemetry=telemetry)  # memory source: empty, reachable
    assert container.jobs.mode == "inline"
    with TestClient(create_app(container=container)) as client:
        headers = await _token(container, Role.DATA_ENGINEER)
        before = client.post(f"{SOURCES}/dw_ch/runs", headers=headers)
        assert before.status_code == 404
        assert "register source 'dw_ch'" in before.json()["detail"]
        assert client.post(f"{SOURCES}/nope/runs", headers=headers).status_code == 404
        client.post(
            SOURCES, headers=headers, json={"source_id": "dw_ch", "display_name": "Warehouse"}
        )
        assert refreshed == []
        ran = client.post(f"{SOURCES}/dw_ch/runs", headers=headers)
        assert ran.status_code == 200
        assert refreshed == ["after the run"]  # cards, values and the Cube model follow
        assert ran.json()["state"] == "succeeded"
        assert ran.json()["run"]["run"]["status"] == "succeeded"
        forced = client.post(f"{SOURCES}/dw_ch/runs", headers=headers, json={"force": True})
        assert forced.status_code == 200
        view = client.get(f"{SOURCES}/dw_ch", headers=headers).json()
        assert view["last_run"]["run_id"] == forced.json()["run"]["run"]["run_id"]


async def test_ingestion_run_endpoint_queues_with_a_broker(
    settings: Settings, telemetry: Telemetry
) -> None:
    brokered = settings.model_copy(
        update={"celery": settings.celery.model_copy(update={"broker_url": SecretStr("memory://")})}
    )
    container = build_container(brokered, telemetry=telemetry)
    with TestClient(create_app(container=container)) as client:
        headers = await _token(container, Role.DATA_ENGINEER)
        client.post(
            SOURCES, headers=headers, json={"source_id": "dw_ch", "display_name": "Warehouse"}
        )
        queued = client.post(f"{SOURCES}/dw_ch/runs", headers=headers)
        assert queued.status_code == 202
        assert (queued.json()["state"], queued.json()["run"]) == ("queued", None)
        # the API only enqueued: no run exists until a worker picks the job up
        assert client.get(f"{SOURCES}/dw_ch", headers=headers).json()["last_run"] is None


async def test_catalog_reads_for_readers_only(settings: Settings, telemetry: Telemetry) -> None:
    container = build_container(settings, telemetry=telemetry)  # memory source: empty catalog
    with TestClient(create_app(container=container)) as client:
        engineer = await _token(container, Role.DATA_ENGINEER)
        analyst = await _token(container, Role.ANALYST)
        viewer = await _token(container, Role.VIEWER)
        assert client.get(f"{SOURCES}/dw_ch/objects", headers=analyst).status_code == 404
        client.post(
            SOURCES, headers=engineer, json={"source_id": "dw_ch", "display_name": "Warehouse"}
        )
        client.post(f"{SOURCES}/dw_ch/runs", headers=engineer)
        for path in ("objects", "relationships"):
            assert client.get(f"{SOURCES}/dw_ch/{path}", headers=analyst).json() == []
            assert client.get(f"{SOURCES}/dw_ch/{path}", headers=viewer).status_code == 403
        missing = client.get(f"{SOURCES}/dw_ch/objects/silver/nope", headers=analyst)
        assert missing.status_code == 404
        assert "no object silver.nope" in missing.json()["detail"]
        # readers may list sources (redacted) but not change or run them
        assert client.get(SOURCES, headers=analyst).status_code == 200
        assert client.post(f"{SOURCES}/dw_ch/runs", headers=analyst).status_code == 403
        assert client.post(f"{SOURCES}/dw_ch/test", headers=analyst).status_code == 403
