"""GET admin/agents: the roster the Agents page shows next to the task timeline."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.agents import KINDS, agent_roster
from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import Role
from harness.observability import Telemetry

PASSWORD = "correct horse battery"


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry)


def test_every_registered_agent_is_on_the_roster(container: Container) -> None:
    assert set(KINDS) == set(container.task_handlers)
    roster = agent_roster(container)
    assert [a.kind for a in roster.agents] == list(KINDS)
    analyst = roster.agents[0]
    assert analyst.name == "Analyst"
    assert analyst.skill.startswith("root-cause-analysis@")
    assert analyst.description
    assert analyst.tools
    assert analyst.budget.max_steps == container.settings.agent.analyst_max_steps
    advisor = roster.agents[1]
    assert advisor.delegates == ["agent.analyst"]
    assert roster.board_size == container.settings.orchestration.board_size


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


def test_admins_only(client: TestClient, container: Container, settings: Settings) -> None:
    url = f"{settings.api.base_path}/{settings.api.version}{settings.routes.admin}/agents"
    admin = _headers(client, container, "ada", Role.ADMIN)
    body = client.get(url, headers=admin).json()
    assert {a["name"] for a in body["agents"]} == {
        "Analyst",
        "Growth Advisor",
        "Metadata Steward",
    }
    analyst = _headers(client, container, "asha", Role.ANALYST)
    assert client.get(url, headers=analyst).status_code == 403
