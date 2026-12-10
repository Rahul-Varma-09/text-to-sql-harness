"""The Configuration page's API (admin/config) and applying saved values at start-up
(app/configuration.py)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

import app.configuration as startup
from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import Role
from harness.observability import Telemetry

PASSWORD = "correct horse battery"


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry)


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


def _url(settings: Settings, path: str = "") -> str:
    return f"{settings.api.base_path}/{settings.api.version}{settings.routes.admin}/config{path}"


def test_admins_see_change_and_reset_settings(
    client: TestClient, container: Container, settings: Settings
) -> None:
    admin = _headers(client, container, "ada", Role.ADMIN)
    view = client.get(_url(settings), headers=admin).json()
    assert view["persistent"] is False  # .env.test keeps the metadata store in memory
    assert view["pending_restart"] == 0
    assert "display" in {c["id"] for c in view["categories"]}

    saved = client.put(
        _url(settings, "/UI_PAGE_SIZE"), json={"value": "50", "note": "longer lists"}, headers=admin
    )
    assert saved.status_code == 200
    body = saved.json()
    assert (body["saved_value"], body["pending_restart"], body["changed_by"]) == ("50", True, "ada")
    assert client.get(_url(settings), headers=admin).json()["pending_restart"] == 1

    history = client.get(_url(settings, "/history"), params={"key": "UI_PAGE_SIZE"}, headers=admin)
    assert [(c["value"], c["note"]) for c in history.json()] == [("50", "longer lists")]

    reset = client.post(_url(settings, "/UI_PAGE_SIZE/reset"), json={}, headers=admin)
    assert reset.json()["saved_value"] is None


def test_bad_values_and_keys_are_refused(
    client: TestClient, container: Container, settings: Settings
) -> None:
    admin = _headers(client, container, "ada", Role.ADMIN)
    bad = client.put(_url(settings, "/UI_PAGE_SIZE"), json={"value": "zero"}, headers=admin)
    assert bad.status_code == 422
    assert "UI_PAGE_SIZE" in bad.json()["detail"]
    secret = client.put(_url(settings, "/LLM_API_KEY"), json={"value": "sk"}, headers=admin)
    assert secret.status_code == 404
    lower = client.put(_url(settings, "/ui_page_size"), json={"value": "5"}, headers=admin)
    assert lower.status_code == 422


def test_only_admins(client: TestClient, container: Container, settings: Settings) -> None:
    analyst = _headers(client, container, "asha", Role.ANALYST)
    assert client.get(_url(settings), headers=analyst).status_code == 403
    put = client.put(_url(settings, "/UI_PAGE_SIZE"), json={"value": "5"}, headers=analyst)
    assert put.status_code == 403
    assert client.get(_url(settings)).status_code == 401


# ------------------------------------------------------------------ at start-up


def _postgres(settings: Settings) -> Settings:
    stores = type(settings.stores).model_validate(
        settings.stores.model_dump(by_alias=True)
        | {
            "META_DB_ADAPTER": "postgres",
            "META_DB_HOST": "db.test",
            "META_DB_USER": "t2s",
            "META_DB_DATABASE": "t2s",
        }
    )
    return Settings.model_validate(
        {name: getattr(settings, name) for name in Settings.model_fields} | {"stores": stores}
    )


def test_saved_values_apply_at_start_up(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def saved(_: Settings) -> dict[str, str]:
        return {"UI_PAGE_SIZE": "50", "QUERY_MAX_ROWS": "-3"}

    monkeypatch.setattr(startup, "read_saved", saved)
    applied = startup.settings_with_saved(_postgres(settings))
    assert applied.ui.page_size == 50
    assert applied.query.max_rows == settings.query.max_rows  # invalid: skipped, logged


def test_an_unreadable_store_starts_on_env(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(_: Settings) -> dict[str, str]:
        raise ConnectionError("refused")

    monkeypatch.setattr(startup, "read_saved", down)
    base = _postgres(settings)
    assert startup.settings_with_saved(base) is base


def test_an_in_memory_store_has_nothing_saved(settings: Settings) -> None:
    assert startup.settings_with_saved(settings) is settings
