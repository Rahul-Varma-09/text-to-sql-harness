"""The semantic store over HTTP: who may read and change it, saves refused with their issues,
and the store written as files. Tests use a copy of the store in a temporary directory."""

import json
import shutil
import time
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import (
    CatalogObject,
    CatalogSource,
    ColumnInfo,
    ColumnProfile,
    FakeClock,
    FakeLlmClient,
    FakeTable,
    InMemorySourceAdapter,
    LlmRequest,
    ObjectKind,
    ObjectRef,
    QueryLogEntry,
    Role,
    SourceObject,
)
from harness.observability import Telemetry
from harness.semantic import PURPOSE as DRAFTING_PURPOSE
from testkit.seed import fake_tables
from testkit.semantic import copy_starter

NOW = datetime(2026, 12, 1, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
async def container(settings: Settings, telemetry: Telemetry, tmp_path: Path) -> Container:
    store = await copy_starter(tmp_path / "model")  # nothing certified
    local = settings.model_copy(
        update={"semantic": settings.semantic.model_copy(update={"store_dir": str(store)})}
    )
    return build_container(local, telemetry=telemetry)


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


@pytest.fixture
def path(settings: Settings) -> str:
    return f"{settings.api.base_path}/{settings.api.version}{settings.routes.semantic}"


async def _token(container: Container, role: Role, domain: str = "operations") -> dict[str, str]:
    email = f"{role.value}.{domain}@example.in"
    await container.auth.create_user(
        email=email,
        display_name="X",
        password="correct horse battery",
        roles=frozenset({role}),
        domains=frozenset({domain}) if role is Role.DOMAIN_HEAD else frozenset(),
    )
    pair = await container.auth.login(email, "correct horse battery", client=email)
    return {"Authorization": f"Bearer {pair.access_token}"}


def _rebuilt(client: TestClient, path: str, headers: dict[str, str]) -> dict[str, Any]:
    """The rebuild status once the run in the background has ended (start-up's refresh may
    still hold the gate when a test asks for a rebuild; the request then folds into it)."""
    for _ in range(200):
        status: dict[str, Any] = client.get(f"{path}/index/rebuild", headers=headers).json()
        if status["state"] in ("done", "failed"):
            return status
        time.sleep(0.005)
    raise AssertionError(f"the rebuild didn't finish: {status}")


async def _catalog_with_vehicles(container: Container) -> None:
    """A registered source with just the vehicles table, for validating that one entity."""
    catalog = container.stores.catalog
    await catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch", engine="memory", display_name="W", created_at=NOW, updated_at=NOW
        )
    )
    columns = ("vehicle_id", "vehicle_type", "status", "city", "transporter_name")
    await catalog.put_object(
        CatalogObject(
            object_id="o-vehicle",
            source_id="dw_ch",
            object=SourceObject(
                ref=ObjectRef(namespace="silver", name="sz_vehicle"),
                kind=ObjectKind.TABLE,
                columns=tuple(
                    ColumnInfo(name=c, native_type="String", nullable=False) for c in columns
                ),
            ),
            object_hash="h",
            first_seen_run="r1",
            last_seen_run="r1",
        )
    )


async def test_who_may_read_and_change(client: TestClient, container: Container, path: str) -> None:
    assert client.get(f"{path}/model").status_code == 401
    viewer = await _token(container, Role.VIEWER)
    assert client.get(f"{path}/model", headers=viewer).status_code == 403
    analyst = await _token(container, Role.ANALYST)
    model = client.get(f"{path}/model", headers=analyst).json()
    assert len(model["entities"]) == 7
    vehicles = client.get(f"{path}/entities/vehicles", headers=analyst).json()
    assert (
        client.put(f"{path}/entities/vehicles", headers=analyst, json=vehicles).status_code == 403
    )
    joined = client.get(
        f"{path}/join-path", headers=analyst, params={"from": "shipments", "to": "customers"}
    )
    assert [s["join"]["to"] for s in joined.json()] == ["orders", "customers"]
    assert client.get(f"{path}/entities/nope", headers=analyst).status_code == 404


async def test_saves_are_validated_and_written(
    client: TestClient, container: Container, path: str
) -> None:
    await _catalog_with_vehicles(container)
    steward = await _token(container, Role.DATA_STEWARD)
    vehicles = client.get(f"{path}/entities/vehicles", headers=steward).json()

    broken = vehicles | {
        "dimensions": [
            *vehicles["dimensions"],
            {"name": "depot", "column": "depot", "type": "string"},
        ]
    }
    refused = client.put(f"{path}/entities/vehicles", headers=steward, json=broken)
    assert refused.status_code == 422
    body = refused.json()
    assert body["detail"] == (
        "the semantic model would be invalid: "
        "dimension depot: silver.sz_vehicle has no column 'depot'"
    )
    assert [(i["code"], i["member"]) for i in body["issues"]] == [("unknown_column", "depot")]

    described = vehicles | {"description": "Every delivery vehicle in the fleet."}
    saved = client.put(f"{path}/entities/vehicles", headers=steward, json=described)
    assert (saved.status_code, saved.json()) == (200, {"warnings": []})
    written = Path(container.settings.semantic.store_dir) / "dw_ch" / "vehicles.yaml"
    assert "description: Every delivery vehicle in the fleet." in written.read_text()

    renamed = client.put(f"{path}/entities/fleet", headers=steward, json=described)
    assert renamed.status_code == 422  # the body names another entity


async def test_certification_and_its_audit_trail(
    client: TestClient, container: Container, path: str
) -> None:
    await _catalog_with_vehicles(container)
    url = f"{path}/entities/vehicles/metrics/vehicle_count/certification"
    body = {"certified": True, "note": "fleet register reconciled"}
    steward = await _token(container, Role.DATA_STEWARD)
    assert client.post(url, headers=steward, json=body).status_code == 403  # not a Domain Head
    sales_head = await _token(container, Role.DOMAIN_HEAD, "sales")
    refused = client.post(url, headers=sales_head, json=body)
    assert refused.status_code == 403
    assert "only its Domain Head certifies it" in refused.json()["detail"]

    ops_head = await _token(container, Role.DOMAIN_HEAD, "operations")
    certified = client.post(url, headers=ops_head, json=body)
    assert (certified.status_code, certified.json()["certified"]) == (200, True)
    missing = client.post(
        f"{path}/entities/vehicles/metrics/nope/certification", headers=ops_head, json=body
    )
    assert missing.status_code == 404

    trail = client.get(
        f"{path}/audit", headers=steward, params={"subject": "vehicles.vehicle_count"}
    ).json()
    me = client.get(f"{path.rsplit('/', 1)[0]}/auth/me", headers=ops_head).json()
    assert [(e["action"], e["actor"], e["note"]) for e in trail] == [
        ("semantic.metric.certify", f"user:{me['user_id']}", "fleet register reconciled")
    ]
    analyst = await _token(container, Role.ANALYST)
    assert client.get(f"{path}/audit", headers=analyst).status_code == 403
    written = Path(container.settings.semantic.store_dir) / "dw_ch" / "vehicles.yaml"
    assert "certified: true" in written.read_text()


async def test_cards_are_searched_rebuilt_and_kept_current(
    client: TestClient, container: Container, path: str
) -> None:
    await _catalog_with_vehicles(container)
    analyst = await _token(container, Role.ANALYST)
    steward = await _token(container, Role.DATA_STEWARD)
    search = f"{path}/cards/search"
    assert client.post(f"{path}/index/rebuild", headers=analyst).status_code == 403
    assert client.get(f"{path}/index/rebuild", headers=analyst).status_code == 403
    started = client.post(f"{path}/index/rebuild", headers=steward)
    assert (started.status_code, started.json()["state"]) == (202, "queued")
    finished = _rebuilt(client, path, steward)  # ran in the background
    assert (finished["state"], finished["percent"], finished["values"]) == ("done", 100, True)
    assert finished["done"] == finished["total"] >= 1  # what changed, plus the Cube model
    rebuilt = finished["result"]["cards"]
    assert (rebuilt["removed"], rebuilt["by_kind"]["entity"], rebuilt["by_kind"]["table"]) == (
        0,
        7,
        0,  # the one catalog table is modelled by vehicles
    )

    params: dict[str, str | int] = {
        "q": "vehicle count",
        "level": 3,
        "domain": "operations",
        "top_k": 3,
    }
    hits = client.get(search, headers=analyst, params=params).json()
    assert hits[0]["ref"] == "vehicles.vehicle_count"
    assert (hits[0]["kind"], hits[0]["level"], hits[0]["certified"]) == ("metric", 3, False)
    assert client.get(search, headers=analyst, params={"q": ""}).status_code == 422
    assert client.get(search, headers=analyst, params={"q": "x", "level": 4}).status_code == 422

    vehicles = client.get(f"{path}/entities/vehicles", headers=steward).json()
    described = vehicles | {"description": "Every delivery van and truck in the fleet."}
    assert client.put(f"{path}/entities/vehicles", headers=steward, json=described).is_success
    entity = client.get(
        search, headers=analyst, params={"q": "delivery van truck", "kind": "entity"}
    ).json()[0]  # refreshed after the save, in the background
    assert (entity["ref"], "Every delivery van and truck" in entity["text"]) == ("vehicles", True)

    ops_head = await _token(container, Role.DOMAIN_HEAD, "operations")
    url = f"{path}/entities/vehicles/metrics/vehicle_count/certification"
    assert client.post(url, headers=ops_head, json={"certified": True}).is_success
    hits = client.get(search, headers=analyst, params=params).json()
    assert (hits[0]["ref"], hits[0]["certified"]) == ("vehicles.vehicle_count", True)


async def test_values_resolve_to_columns(
    client: TestClient, container: Container, path: str
) -> None:
    await _catalog_with_vehicles(container)
    await container.stores.catalog.put_profiles(
        "o-vehicle",
        "r1",
        [
            ColumnProfile(
                column="city",
                null_fraction=0.0,
                distinct_estimate=2,
                top_values=(("Pune", 30), ("Mumbai", 20)),
                sampled_rows=50,
            )
        ],
        NOW,
    )
    analyst = await _token(container, Role.ANALYST)
    steward = await _token(container, Role.DATA_STEWARD)
    client.post(f"{path}/index/rebuild", headers=steward)
    rebuilt = _rebuilt(client, path, steward)["result"]
    assert (rebuilt["values"]["columns"], rebuilt["values"]["values"]) == (1, 2)

    resolve = f"{path}/values/resolve"
    params: dict[str, str | list[str]] = {"q": "vans in Pune", "entity": ["vehicles"]}
    (best, *_) = client.get(resolve, headers=analyst, params=params).json()
    assert (best["value"], best["column"], best["dimension"], best["exact"]) == (
        "Pune",
        "city",
        "vehicles.city",
        True,
    )
    assert best["share"] == 0.6
    assert client.get(resolve, params=params).status_code == 401


async def test_saves_regenerate_the_cube_model(
    settings: Settings, telemetry: Telemetry, tmp_path: Path, path: str
) -> None:
    shutil.copytree(REPO / "semantic" / "model", tmp_path / "model")
    cubed = settings.model_copy(
        update={
            "semantic": settings.semantic.model_copy(
                update={"store_dir": str(tmp_path / "model"), "engine": "cube"}
            ),
            "cube": settings.cube.model_copy(update={"model_dir": str(tmp_path / "cube")}),
        }
    )
    container = build_container(cubed, telemetry=telemetry)
    await _catalog_with_vehicles(container)
    source = await container.stores.catalog.get_source("dw_ch")
    assert source is not None
    await container.stores.catalog.upsert_source(source.model_copy(update={"engine": "clickhouse"}))
    with TestClient(create_app(container=container)) as client:
        generated = tmp_path / "cube" / "vehicles.yml"
        assert generated.exists()  # written when the app started
        assert not (tmp_path / "cube" / "orders.yml").exists()  # its table isn't in the catalog
        steward = await _token(container, Role.DATA_STEWARD)
        vehicles = client.get(f"{path}/entities/vehicles", headers=steward).json()
        described = vehicles | {"description": "Every van and truck."}
        assert client.put(f"{path}/entities/vehicles", headers=steward, json=described).is_success
        assert "description: Every van and truck." in generated.read_text()  # in the background


async def test_saves_rebuild_values_but_certifications_do_not(
    container: Container, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A certification changes no dimension's values, so it rebuilds the cards and the Cube
    model only; a saved entity may add dimensions, so it rebuilds the value index too."""
    asked: list[bool] = []

    async def semantic_changed(self: Container, *, values: bool = True) -> None:
        asked.append(values)

    monkeypatch.setattr(Container, "semantic_changed", semantic_changed)
    await _catalog_with_vehicles(container)
    with TestClient(create_app(container=container)) as client:
        ops_head = await _token(container, Role.DOMAIN_HEAD, "operations")
        url = f"{path}/entities/vehicles/metrics/vehicle_count/certification"
        assert client.post(url, headers=ops_head, json={"certified": True}).status_code == 200
        assert asked == [False]
        editor = await _token(container, Role.DATA_STEWARD)
        entity = client.get(f"{path}/entities/vehicles", headers=editor).json()
        saved = client.put(f"{path}/entities/vehicles", headers=editor, json=entity)
        assert saved.status_code == 200
        assert asked == [False, True]


async def test_many_metrics_are_certified_with_one_refresh(
    container: Container, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []

    async def semantic_changed(self: Container, *, values: bool = True) -> None:
        asked.append(values)

    monkeypatch.setattr(Container, "semantic_changed", semantic_changed)
    await _catalog_with_vehicles(container)  # only vehicles validates against this catalog
    url = f"{path}/certifications"

    def body(*refs: str, certified: bool = True) -> dict[str, object]:
        pairs = [r.split(".") for r in refs]
        return {"certified": certified, "metrics": [{"entity": e, "metric": m} for e, m in pairs]}

    with TestClient(create_app(container=container)) as client:
        ops_head = await _token(container, Role.DOMAIN_HEAD, "operations")
        steward = await _token(container, Role.DATA_STEWARD)
        assert (
            client.post(url, headers=steward, json=body("vehicles.vehicle_count")).status_code
            == 403
        )
        assert client.post(url, headers=ops_head, json=body()).status_code == 422
        refused = client.post(
            url, headers=ops_head, json=body("vehicles.vehicle_count", "orders.order_count")
        )
        assert refused.status_code == 403  # sales: not this Domain Head's
        broken = client.post(
            url, headers=ops_head, json=body("vehicles.vehicle_count", "trips.trip_count")
        )
        assert broken.status_code == 422  # trips' table isn't in this catalog
        assert asked == []
        vehicle = client.get(f"{path}/entities/vehicles", headers=steward).json()
        assert not vehicle["metrics"][0]["certified"]  # all or nothing

        done = client.post(url, headers=ops_head, json=body("vehicles.vehicle_count"))
        assert done.status_code == 200
        assert [(m["name"], m["certified"]) for m in done.json()] == [("vehicle_count", True)]
        assert asked == [False]
        withdrawn = client.post(
            url,
            headers=ops_head,
            json=body("vehicles.vehicle_count", "trips.trip_count", certified=False),
        )
        assert [m["certified"] for m in withdrawn.json()] == [False, False]
        assert asked == [False, False]  # one refresh per batch


async def test_a_rebuild_keeps_cached_answers_but_a_change_drops_them(
    container: Container, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    dropped: list[str] = []

    async def invalidate() -> int:
        dropped.append("cache")
        return 0

    monkeypatch.setattr(container.semantic_cache, "invalidate", invalidate)
    await _catalog_with_vehicles(container)
    with TestClient(create_app(container=container)) as client:
        steward = await _token(container, Role.DATA_STEWARD)
        assert client.post(f"{path}/index/rebuild", headers=steward).status_code == 202
        assert _rebuilt(client, path, steward)["state"] == "done"
        assert dropped == []  # the model didn't change
        vehicles = client.get(f"{path}/entities/vehicles", headers=steward).json()
        assert client.put(f"{path}/entities/vehicles", headers=steward, json=vehicles).is_success
        assert dropped == ["cache"]


# ---------------------------------------------------------------- metric drafts (P2.6)

DRAFT_LOG = (
    "SELECT sum(total_amount) AS delivered_revenue FROM silver.order_summary "
    "WHERE order_status = 'delivered'",
    "SELECT uniqExact(customer_id) AS buyers FROM silver.order_summary",
)


def _named(request: LlmRequest) -> str:
    sent = json.loads(request.messages[0].content)["candidates"]
    return json.dumps(
        {
            "drafts": [
                {
                    "id": c["id"],
                    "keep": True,
                    "name": c["aliases"][0],
                    "description": c["computes"],
                    "synonyms": [],
                    "format": "number",
                    "reason": "",
                }
                for c in sent
            ]
        }
    )


@pytest.fixture
async def drafting(
    settings: Settings, telemetry: Telemetry, tmp_path: Path
) -> AsyncIterator[tuple[TestClient, Container]]:
    """The API with a query log that keeps two aggregates the model lacks, and a scripted
    small model naming them."""
    store = await copy_starter(tmp_path / "model")
    local = settings.model_copy(
        update={"semantic": settings.semantic.model_copy(update={"store_dir": str(store)})}
    )
    clock = FakeClock(NOW)
    tables = fake_tables(["silver.order_summary"])
    log = [
        QueryLogEntry(statement=s, executed_at=NOW, duration_ms=3, user=u)
        for s in DRAFT_LOG
        for u in ("asha", "ravi", "meena")
    ]
    container = build_container(
        local,
        telemetry=telemetry,
        clock=clock,
        llm=FakeLlmClient({DRAFTING_PURPOSE: _named}),
        source_adapters=lambda sid, _: InMemorySourceAdapter(
            sid, tables, clock=clock, query_log=log, engine="clickhouse"
        ),
    )
    await _catalog_with(container, tables[0])
    with TestClient(create_app(container=container)) as client:
        yield client, container


async def _catalog_with(container: Container, table: FakeTable) -> None:
    catalog = container.stores.catalog
    await catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch", engine="memory", display_name="W", created_at=NOW, updated_at=NOW
        )
    )
    await catalog.put_object(
        CatalogObject(
            object_id="o-orders",
            source_id="dw_ch",
            object=SourceObject(
                ref=ObjectRef(namespace=table.namespace, name=table.name),
                kind=ObjectKind.TABLE,
                columns=tuple(
                    ColumnInfo(name=name, native_type=kind, nullable=False)
                    for name, kind in table.columns
                ),
            ),
            object_hash="h",
            first_seen_run="r1",
            last_seen_run="r1",
        )
    )


async def test_metrics_are_drafted_accepted_uncertified_and_dismissed(
    drafting: tuple[TestClient, Container], path: str
) -> None:
    client, container = drafting
    analyst = await _token(container, Role.ANALYST)
    steward = await _token(container, Role.DATA_STEWARD)
    assert client.get(f"{path}/drafts", headers=analyst).json() == []
    run_path = f"{path}/drafts/run"
    assert client.post(run_path, json={"source": "dw_ch"}, headers=analyst).status_code == 403
    assert client.post(run_path, json={"source": "nope"}, headers=steward).status_code == 404

    run = client.post(run_path, json={"source": "dw_ch"}, headers=steward)
    assert run.status_code == 200, run.text
    assert (len(run.json()["drafted"]), run.json()["statements"]) == (2, 6)
    drafts = client.get(f"{path}/drafts", params={"status": "open"}, headers=analyst).json()
    by_name = {d["metric"]["name"]: d for d in drafts}
    assert set(by_name) == {"delivered_revenue", "buyers"}
    assert not any(d["metric"]["certified"] for d in drafts)

    delivered = by_name["delivered_revenue"]["id"]
    accept = f"{path}/drafts/{delivered}/accept"
    assert client.post(accept, json={}, headers=analyst).status_code == 403
    accepted = client.post(accept, json={"note": "finance uses it"}, headers=steward)
    assert accepted.status_code == 200, accepted.text
    assert (accepted.json()["name"], accepted.json()["certified"]) == ("delivered_revenue", False)
    orders = client.get(f"{path}/entities/orders", headers=analyst).json()
    saved = next(m for m in orders["metrics"] if m["name"] == "delivered_revenue")
    assert saved["certified"] is False  # a Domain Head certifies it later
    assert client.post(accept, json={}, headers=steward).status_code == 409

    buyers = by_name["buyers"]["id"]
    dismissed = client.post(
        f"{path}/drafts/{buyers}/dismiss", json={"note": "not used"}, headers=steward
    )
    assert dismissed.json()["status"] == "dismissed"
    assert client.get(f"{path}/drafts", params={"status": "open"}, headers=analyst).json() == []
    assert client.post(f"{path}/drafts/x/dismiss", json={}, headers=steward).status_code == 404
