"""Auth over HTTP: cookie-carried refresh, generic failures, admin-only management."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import FakeClock, Role
from harness.observability import Telemetry

PASSWORD = "correct horse battery"
AUTH = "/api/v1/auth"


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    clock = FakeClock(datetime(2026, 11, 30, 9, 0, tzinfo=UTC))
    return build_container(settings, telemetry=telemetry, clock=clock)


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


async def _user(container: Container, email: str, *roles: Role) -> None:
    await container.auth.create_user(
        email=email, display_name=email.split("@")[0], password=PASSWORD, roles=frozenset(roles)
    )


def _login(client: TestClient, email: str, password: str = PASSWORD) -> str:
    response = client.post(f"{AUTH}/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_login_sets_a_scoped_httponly_refresh_cookie(
    client: TestClient, container: Container
) -> None:
    await _user(container, "asha@example.in", Role.VIEWER)
    response = client.post(f"{AUTH}/login", json={"email": "asha@example.in", "password": PASSWORD})
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert "refresh" not in str(body)  # the refresh token never reaches page scripts
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("t2s_refresh=")
    for part in ("httponly", "samesite=strict", f"path={AUTH}", "max-age=604800"):
        assert part in cookie
    assert "secure" not in cookie  # APP_ENV=dev only
    assert response.headers["cache-control"] == "no-store"


async def test_failures_are_generic(client: TestClient, container: Container) -> None:
    await _user(container, "asha@example.in", Role.VIEWER)
    wrong = client.post(f"{AUTH}/login", json={"email": "asha@example.in", "password": "x" * 12})
    unknown = client.post(f"{AUTH}/login", json={"email": "who@example.in", "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": "invalid email or password"}


async def test_me_refresh_and_logout(client: TestClient, container: Container) -> None:
    await _user(container, "asha@example.in", Role.VIEWER)
    token = _login(client, "asha@example.in")
    me = client.get(f"{AUTH}/me", headers=_bearer(token)).json()
    assert (me["email"], me["roles"], me["db_role"]) == (
        "asha@example.in",
        ["viewer"],
        "harness_ro",
    )

    refreshed = client.post(f"{AUTH}/refresh")  # the cookie jar sends the refresh cookie
    assert refreshed.status_code == 200
    assert (
        client.get(f"{AUTH}/me", headers=_bearer(refreshed.json()["access_token"])).status_code
        == 200
    )

    assert client.post(f"{AUTH}/logout").status_code == 204
    assert client.post(f"{AUTH}/refresh").status_code == 401


def test_refresh_without_a_session(client: TestClient) -> None:
    assert client.post(f"{AUTH}/refresh").status_code == 401


async def test_rate_limited_logins_get_429(
    client: TestClient, container: Container, settings: Settings
) -> None:
    await _user(container, "asha@example.in", Role.VIEWER)
    for _ in range(settings.auth.login_rate_per_min):
        client.post(f"{AUTH}/login", json={"email": "asha@example.in", "password": "x" * 12})
    response = client.post(f"{AUTH}/login", json={"email": "asha@example.in", "password": PASSWORD})
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0


async def test_user_management_is_admin_only(client: TestClient, container: Container) -> None:
    await _user(container, "asha@example.in", Role.VIEWER)
    await _user(container, "root@example.in", Role.ADMIN)
    viewer, admin = _login(client, "asha@example.in"), _login(client, "root@example.in")
    assert client.get(f"{AUTH}/users", headers=_bearer(viewer)).status_code == 403

    created = client.post(
        f"{AUTH}/users",
        headers=_bearer(admin),
        json={
            "email": "kabir@example.in",
            "display_name": "Kabir",
            "password": "temporary password",
            "roles": ["domain_head"],
            "domains": ["sales"],
        },
    )
    assert created.status_code == 201, created.text
    kabir = created.json()
    assert kabir["must_change_password"] is True
    assert "password_hash" not in kabir

    duplicate = client.post(
        f"{AUTH}/users",
        headers=_bearer(admin),
        json={
            "email": "KABIR@example.in",
            "display_name": "K",
            "password": "x" * 12,
            "roles": ["viewer"],
        },
    )
    assert duplicate.status_code == 409

    weak = client.post(
        f"{AUTH}/users",
        headers=_bearer(admin),
        json={
            "email": "z@example.in",
            "display_name": "Z",
            "password": "short",
            "roles": ["viewer"],
        },
    )
    assert weak.status_code == 422

    patched = client.patch(
        f"{AUTH}/users/{kabir['user_id']}", headers=_bearer(admin), json={"is_active": False}
    )
    assert patched.json()["is_active"] is False
    emails = [u["email"] for u in client.get(f"{AUTH}/users", headers=_bearer(admin)).json()]
    assert emails == ["asha@example.in", "kabir@example.in", "root@example.in"]
    assert client.patch(f"{AUTH}/users/nobody", headers=_bearer(admin), json={}).status_code == 404


async def test_admin_cannot_lock_themselves_out(client: TestClient, container: Container) -> None:
    await _user(container, "root@example.in", Role.ADMIN)
    admin = _login(client, "root@example.in")
    me = client.get(f"{AUTH}/me", headers=_bearer(admin)).json()
    response = client.patch(
        f"{AUTH}/users/{me['user_id']}", headers=_bearer(admin), json={"roles": ["viewer"]}
    )
    assert response.status_code == 409


async def test_role_mappings(client: TestClient, container: Container) -> None:
    await _user(container, "root@example.in", Role.ADMIN)
    admin = _login(client, "root@example.in")
    body = client.put(
        f"{AUTH}/role-mappings/viewer", headers=_bearer(admin), json={"db_role": "sales_reader"}
    ).json()
    assert body == {"default_db_role": "harness_ro", "mappings": {"viewer": "sales_reader"}}
    cleared = client.put(
        f"{AUTH}/role-mappings/viewer", headers=_bearer(admin), json={"db_role": None}
    )
    assert cleared.json()["mappings"] == {}


def test_bootstrap_admin_is_created_at_startup(settings: Settings, telemetry: Telemetry) -> None:

    configured = settings.model_copy(
        update={
            "auth": settings.auth.model_copy(
                update={
                    "bootstrap_admin_email": "root@example.in",
                    "bootstrap_admin_password": SecretStr("bootstrap password"),
                }
            )
        }
    )
    container = build_container(configured, telemetry=telemetry)
    with TestClient(create_app(container=container)) as client:
        token = _login(client, "root@example.in", "bootstrap password")
        me = client.get(f"{AUTH}/me", headers=_bearer(token)).json()
        assert me["roles"] == ["admin"]
        assert me["must_change_password"] is True


def test_no_bootstrap_admin_without_startup_writes(
    settings: Settings, telemetry: Telemetry
) -> None:
    configured = settings.model_copy(
        update={
            "auth": settings.auth.model_copy(
                update={
                    "bootstrap_admin_email": "root@example.in",
                    "bootstrap_admin_password": SecretStr("bootstrap password"),
                }
            ),
            "stores": settings.stores.model_copy(update={"meta_db_startup_writes": False}),
        }
    )
    container = build_container(configured, telemetry=telemetry)
    with TestClient(create_app(container=container)) as client:
        users = client.portal.call(container.stores.users.list_users)  # type: ignore[union-attr]
    assert users == ()  # in production the deployment SQL creates the first admin


def test_store_adapter_comes_from_settings(settings: Settings) -> None:
    from app.stores import UnknownStoreAdapterError, available_store_adapters
    from harness.core import InMemoryStores

    assert "memory" in available_store_adapters()
    assert isinstance(build_container(settings).stores, InMemoryStores)
    missing = settings.model_copy(
        update={
            "stores": settings.stores.model_copy(
                update={
                    "meta_db_adapter": "nosuch",
                    "meta_db_host": "db",
                    "meta_db_database": "t2s_meta",
                }
            )
        }
    )
    with pytest.raises(UnknownStoreAdapterError, match="nosuch is not installed"):
        build_container(missing)
