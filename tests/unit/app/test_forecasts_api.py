"""Forecasts over HTTP (ROUTE_FORECASTS, P8.8): the catalog, a published forecast with its
history, scenarios (for the people who plan), explanations, and a run on demand (admins)."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import FakeLlmClient, Role, StoredForecast
from harness.forecast.explain import PURPOSE
from harness.observability import Telemetry
from testkit.forecast_runs import CITY, STATE, weekly_revenue

PASSWORD = "correct horse battery"
BAD = "not json"  # the explainer falls back to its template


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry, llm=FakeLlmClient({PURPOSE: BAD}))


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


class Api:
    def __init__(self, client: TestClient, settings: Settings) -> None:
        self.client = client
        self.base = f"{settings.api.base_path}/{settings.api.version}{settings.routes.forecasts}"
        self.headers: dict[str, dict[str, str]] = {}
        self.container: Container = client.app.state.container  # type: ignore[attr-defined]

    def call(self, fn: Any) -> Any:
        return self.client.portal.call(fn)  # type: ignore[union-attr]

    def add(self, name: str, *roles: Role) -> None:
        email = f"{name}@example.in"
        c = self.container
        self.call(
            lambda: c.auth.create_user(
                email=email,
                display_name=name,
                password=PASSWORD,
                roles=frozenset(roles),
                domains=frozenset(),
            )
        )
        pair = self.call(lambda: c.auth.login(email, PASSWORD, client=email))
        self.headers[name] = {"Authorization": f"Bearer {pair.access_token}"}

    def publish(self) -> None:
        async def store() -> None:
            run = await weekly_revenue(await self.container.semantic.model())
            await self.container.stores.forecasts.save(
                StoredForecast(
                    run_id=uuid4(),
                    spec_id=run.spec.id,
                    version=run.published.version,
                    published_at=run.published.published_at,
                    document=run.model_dump(mode="json"),
                )
            )

        self.call(store)

    def get(self, who: str, path: str = "") -> Any:
        return self.client.get(f"{self.base}{path}", headers=self.headers[who])

    def post(self, who: str, path: str, body: Any = None) -> Any:
        return self.client.post(f"{self.base}{path}", headers=self.headers[who], json=body or {})


@pytest.fixture
def api(client: TestClient, settings: Settings) -> Api:
    api = Api(client, settings)
    api.add("asha", Role.ANALYST)
    api.add("vik", Role.VIEWER)
    api.add("root", Role.ADMIN)
    return api


def test_the_catalog_lists_what_is_forecast_and_what_isnt_yet(api: Api) -> None:
    empty = api.get("vik").json()
    assert [i["spec_id"] for i in empty["items"]] == [
        "weekly-revenue",
        "weekly-orders",
        "monthly-revenue",
    ]
    assert {i["status"] for i in empty["items"]} == {"not_published"}
    assert (empty["can_run"], empty["can_scenario"]) == (False, False)
    api.publish()
    items = {i["spec_id"]: i for i in api.get("asha").json()["items"]}
    assert (items["weekly-revenue"]["status"], items["weekly-revenue"]["series"]) == ("ok", 6)
    assert items["weekly-revenue"]["published"]["version"].startswith("weekly-revenue@")
    assert api.get("root").json()["can_run"] is True


def test_a_published_forecast_comes_with_its_history(api: Api) -> None:
    assert api.get("vik", "/weekly-revenue").status_code == 404  # not published yet
    api.publish()
    body = api.get("vik", "/weekly-revenue").json()
    assert (body["title"], body["format"], body["granularity"]) == (
        "Weekly revenue",
        "currency",
        "week",
    )
    assert body["hierarchy"] == [STATE, CITY]
    assert body["levels"] == [80, 95]
    assert len(body["periods"]) == 4
    assert len(body["history_periods"]) == 104
    total = body["series"][0]
    assert (total["segment"], total["label"]) == ({}, "overall")
    assert len(total["history"]) == 104
    assert total["history"][-1] is not None
    assert {i["level"] for i in total["intervals"]} == {80, 95}
    city = next(s for s in body["series"] if s["label"] == "state KA, city Bengaluru")
    assert city["segment"] == {STATE: "KA", CITY: "Bengaluru"}
    assert (city["model"], city["fallback"], city["folds"]) == ("ets", False, 3)
    assert body["can_scenario"] is False  # a viewer
    assert api.get("vik", "/nope").status_code == 404


def test_planners_run_scenarios_viewers_dont(api: Api) -> None:
    api.publish()
    body = {
        "name": "KA push",
        "adjustments": [
            {"kind": "scale", "value": 0.1, "segment": {STATE: "KA"}},
        ],
    }
    assert api.post("vik", "/weekly-revenue/scenarios", body).status_code == 403
    out = api.post("asha", "/weekly-revenue/scenarios", body)
    assert out.status_code == 200, out.text
    result = out.json()
    assert result["name"] == "KA push"
    moved = {json.dumps(s["segment"]) for s in result["series"] if s["total_delta"]}
    assert json.dumps({}) in moved
    assert json.dumps({STATE: "KA"}) in moved
    ka = next(s for s in result["series"] if s["segment"] == {STATE: "KA"})
    assert ka["change"] == pytest.approx(0.1)
    bad = api.post(
        "asha",
        "/weekly-revenue/scenarios",
        {
            "name": "x",
            "adjustments": [{"kind": "scale", "value": 0.1, "segment": {STATE: "GA"}}],
        },
    )
    assert (bad.status_code, bad.json()["detail"]) == (422, "no forecast series for state GA")


def test_anyone_signed_in_gets_an_explanation(api: Api) -> None:
    api.publish()
    out = api.post("vik", "/weekly-revenue/explanation", {"segment": {STATE: "KA"}})
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["fallback"] is True  # the scripted model answered badly: the template
    assert "80% prediction interval" in body["range"]
    skipped = api.post("vik", "/weekly-revenue/explanation", {"segment": {CITY: "Mysuru"}})
    assert skipped.status_code == 422  # a city alone skips its state


def test_only_admins_run_the_forecasts_now(api: Api) -> None:
    assert api.post("asha", "/run").status_code == 403
