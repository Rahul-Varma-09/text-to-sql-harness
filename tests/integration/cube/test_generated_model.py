"""T3 (P2.13): Cube Core loads the model generated from the semantic store and answers on the
ClickHouse seed: the same numbers as ClickHouse, joins without double counting, access by
domain group, and a certification reaching Cube's metadata after the next write.

Needs `make infra-up` (which starts Cube, mounting CUBE_MODEL_DIR) and `make infra-seed`.
The test writes the generated model into CUBE_MODEL_DIR; Cube recompiles when it changes.
"""

import shutil
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import clickhouse_connect
import httpx
import jwt
import pytest

from app.sources import source_adapter_factory
from harness.config import load_settings
from harness.core import CatalogSource, InMemoryCatalogStore, SystemClock
from harness.knowledge import IngestionService
from harness.semantic import (
    ALL_DOMAINS_GROUP,
    CubeModelWriter,
    YamlSemanticStore,
    domain_group,
    model_version,
)
from testkit.seed import load_infra_env

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})
INFRA = load_infra_env()
MODEL_DIR = REPO_ROOT / SETTINGS.cube.model_dir


def _token(groups: list[str]) -> str:
    secret = SETTINGS.cube.api_secret
    assert secret is not None
    claims = {"groups": groups, "db_role": INFRA.ro_user}
    return jwt.encode(claims, secret.get_secret_value(), algorithm="HS256")


def cube(path: str, query: dict[str, Any] | None = None, groups: list[str] | None = None) -> Any:
    """Cube's REST API, retrying "Continue wait"; errors raise with Cube's message."""
    assert SETTINGS.cube.api_url is not None
    url = f"{SETTINGS.cube.api_url}/cubejs-api/v1/{path}"
    headers = {
        "Authorization": _token(groups if groups is not None else [ALL_DOMAINS_GROUP]),
        "x-request-id": f"{uuid.uuid4()}-span-1",
    }
    deadline = time.monotonic() + SETTINGS.cube.timeout_s
    while True:
        if query is None:
            response = httpx.get(url, headers=headers, timeout=SETTINGS.cube.timeout_s)
        else:
            response = httpx.post(
                url, json={"query": query}, headers=headers, timeout=SETTINGS.cube.timeout_s
            )
        body = response.json()
        if body.get("error") == "Continue wait" and time.monotonic() < deadline:
            continue
        if response.status_code >= 400 or "error" in body:
            raise AssertionError(f"Cube {response.status_code}: {body.get('error', body)}")
        return body


def load(query: dict[str, Any], groups: list[str] | None = None) -> list[dict[str, Any]]:
    return list(cube("load", query, groups)["data"])


def clickhouse(sql: str) -> list[tuple[Any, ...]]:
    client = clickhouse_connect.get_client(
        host=INFRA.host,
        port=INFRA.ch_http_port,
        username=INFRA.ch_admin_user,
        password=INFRA.ch_admin_password,
        settings={"join_use_nulls": 1},
    )
    try:
        return [tuple(r) for r in client.query(sql).result_rows]
    finally:
        client.close()


def _num(value: Any) -> float:
    return float(Decimal(str(value)))


async def _catalog() -> InMemoryCatalogStore:
    """The seed's catalog as one ingestion run (introspection only) leaves it."""
    catalog = InMemoryCatalogStore()
    clock = SystemClock()
    now = datetime.now(UTC)
    await catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch",
            engine="clickhouse",
            display_name="Warehouse",
            created_at=now,
            updated_at=now,
        )
    )
    await IngestionService(
        SETTINGS.sources,
        catalog,
        source_adapter_factory(SETTINGS, clock),
        clock,
        stages=[],
        stale_after_s=SETTINGS.celery.task_time_limit_s,
    ).run("dw_ch")
    return catalog


@pytest.fixture
async def store(tmp_path: Path) -> YamlSemanticStore:
    """A copy of the starter semantic store, so the test can certify without touching it."""
    shutil.copytree(REPO_ROOT / "semantic" / "model", tmp_path / "model")
    return YamlSemanticStore(tmp_path / "model")


@pytest.fixture
async def writer(store: YamlSemanticStore) -> CubeModelWriter:
    writer = CubeModelWriter(store, await _catalog(), MODEL_DIR)
    result = await writer.write()
    assert result.skipped == ()
    return writer


async def test_cube_serves_the_generated_model(writer: CubeModelWriter) -> None:
    meta = cube("meta")
    assert sorted(c["name"] for c in meta["cubes"]) == [
        "customers",
        "fulfilment_centres",
        "items",
        "orders",
        "shipments",
        "trips",
        "vehicles",
    ]
    (revenue,) = load({"measures": ["orders.revenue"]})
    (expected,) = clickhouse("SELECT sum(total_amount) FROM silver.order_summary FINAL")
    assert _num(revenue["orders.revenue"]) == pytest.approx(_num(expected[0]))

    by_status = load(
        {
            "measures": ["orders.discounts"],
            "dimensions": ["orders.order_status"],
            "filters": [
                {"member": "orders.is_cancelled", "operator": "equals", "values": ["false"]}
            ],
        }
    )  # a boolean over an integer flag filters (toBool)
    truth = dict(
        clickhouse(
            "SELECT order_status, sum(discount_amount) FROM silver.order_summary FINAL"
            " WHERE is_cancelled != 1 GROUP BY 1"
        )
    )
    assert {r["orders.order_status"]: _num(r["orders.discounts"]) for r in by_status} == {
        k: pytest.approx(_num(v)) for k, v in truth.items()
    }

    crates = load({"measures": ["trips.crates"], "dimensions": ["shipments.app_status"]})
    fair = dict(
        clickhouse(
            "SELECT app_status, sum(c) FROM (SELECT DISTINCT s.app_status, t.trip_id,"
            " t.group_crates_count AS c FROM silver.sz_shipment AS s FINAL"
            " LEFT JOIN silver.sz_trip AS t FINAL ON s.trip_id = t.trip_id) GROUP BY 1"
        )
    )  # each trip's crates counted once per status, however many shipments it has
    assert {r["shipments.app_status"]: _num(r["trips.crates"]) for r in crates} == {
        k: pytest.approx(_num(v)) for k, v in fair.items()
    }

    sql = cube("sql", {"measures": ["vehicles.vehicle_count"]})["sql"]["sql"][0]
    assert "FROM silver.sz_vehicle FINAL" in sql  # ReplacingMergeTree read with FINAL


async def test_domain_groups_decide_access(writer: CubeModelWriter) -> None:
    query = {"measures": ["vehicles.vehicle_count"]}
    (row,) = load(query, [domain_group("operations")])
    assert (
        int(row["vehicles.vehicle_count"])
        == clickhouse("SELECT count() FROM silver.sz_vehicle FINAL")[0][0]
    )
    with pytest.raises(AssertionError, match="hidden member"):
        load(query, [domain_group("sales")])  # vehicles belong to operations
    with pytest.raises(AssertionError, match="hidden member"):
        load(query, [])


async def test_a_certification_reaches_cube(
    writer: CubeModelWriter, store: YamlSemanticStore
) -> None:
    def certified() -> bool:
        cubes = {c["name"]: c for c in cube("meta")["cubes"]}
        measure = next(m for m in cubes["trips"]["measures"] if m["name"] == "trips.trip_count")
        return bool(measure.get("meta", {}).get("certified"))

    assert not certified()
    before = model_version(MODEL_DIR)
    trips = (await store.load()).entity("trips")
    assert trips is not None
    await store.put_entity(
        trips.model_copy(
            update={
                "metrics": tuple(
                    m.model_copy(update={"certified": m.name == "trip_count"})
                    for m in trips.metrics
                )
            }
        )
    )
    result = await writer.write()
    assert result.written == ("trips.yml",)
    assert model_version(MODEL_DIR) != before
    assert certified()  # Cube recompiled on its next request (schemaVersion)
