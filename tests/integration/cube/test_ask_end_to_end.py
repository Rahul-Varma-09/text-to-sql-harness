"""T3 (P3.11): one question through the streaming endpoint with the real query plane below the
model calls: Cube compiles, the validator EXPLAINs on ClickHouse, the query runs as the user's
role, and both caches live in Redis. The language model is scripted (its calls have their own
replay tests); conversations and vectors stay in memory.

Checks: the answer's rows are ClickHouse's own numbers; asking again comes from the semantic
cache in Redis; the Pune-only role gets its own answer, never the cached one.

Needs `make infra-up` and `make infra-seed`."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import clickhouse_connect
import pytest
from fastapi.testclient import TestClient

from adapter_cache_redis import redis_cache
from app.container import Container, build_container
from app.factory import create_app
from harness.config import load_settings
from harness.core import (
    FakeLlmClient,
    InMemoryStores,
    InMemoryVectorStore,
    LlmRequest,
    Principal,
    PrincipalKind,
    Role,
)
from testkit.cube import seed_catalog, write_starter_model
from testkit.seed import load_infra_env
from testkit.sessions import session_headers_now

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse, pytest.mark.redis]

REPO_ROOT = Path(__file__).resolve().parents[3]
BASE = load_settings(REPO_ROOT / ".env.integration", environ={})
SETTINGS = BASE.model_copy(
    update={
        "stores": BASE.stores.model_copy(update={"meta_db_adapter": "memory"}),
        "cache": BASE.cache.model_copy(update={"key_prefix": f"t2s:test:{uuid4().hex[:8]}:"}),
    }
)
INFRA = load_infra_env()
QUERY = {
    "version": 1,
    "metrics": ["vehicles.vehicle_count"],
    "dimensions": ["vehicles.city"],
    "filters": [],
    "time": None,
    "order_by": [{"member": "vehicles.vehicle_count", "direction": "desc"}],
    "limit": None,
}


def _llm(request: LlmRequest) -> str:
    match request.purpose:
        case "router":
            return json.dumps(
                {"route": "L1", "reason": "a new question", "clarification": "", "injection": False}
            )
        case "ir_generation":
            return json.dumps({"status": "ok", "reason": "Vehicles per city.", "query": QUERY})
        case _:
            return json.dumps(
                {
                    "headline": "The fleet is spread across several cities.",
                    "key_findings": ["Every city in the result has vehicles."],
                    "breakdown": "",
                    "trend": "",
                    "follow_ups": [],
                }
            )


def _user(role: str) -> Principal:
    return Principal(
        subject_id=f"u-{role}",
        kind=PrincipalKind.USER,
        display_name=role,
        roles=frozenset({Role.VIEWER}),
        db_role=role,
    )


@pytest.fixture
async def container() -> Container:
    """The app's own catalog holds the seed, so the Cube model it regenerates at startup is
    the starter model (an empty catalog would generate, and so leave, no cubes)."""
    stores = InMemoryStores()
    await seed_catalog(SETTINGS, catalog=stores.catalog)
    await write_starter_model(SETTINGS)
    llm = FakeLlmClient(dict.fromkeys(("router", "ir_generation", "answer_composition"), _llm))
    return build_container(SETTINGS, llm=llm, vectors=InMemoryVectorStore(), stores=stores)


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


def _ask(
    client: TestClient, container: Container, principal: Principal, **body: Any
) -> list[dict[str, Any]]:
    api = container.settings.api
    response = client.post(
        f"{api.base_path}/{api.version}{container.settings.routes.ask}",
        json={"question": "how many vehicles per city", **body},
        headers=session_headers_now(container, principal),
    )
    assert response.status_code == 200, response.text
    return [
        json.loads(frame.split("\n", 1)[1].removeprefix("data: "))
        for frame in response.text.strip().split("\n\n")
    ]


def _clickhouse_counts() -> dict[str | None, int]:
    admin = clickhouse_connect.get_client(
        host=INFRA.host,
        port=INFRA.ch_http_port,
        username=INFRA.ch_admin_user,
        password=INFRA.ch_admin_password,
    )
    try:
        rows = admin.query(
            "SELECT city, count() FROM silver.sz_vehicle FINAL GROUP BY city"
        ).result_rows
    finally:
        admin.close()
    return {(None if city is None else str(city)): int(count) for city, count in rows}


async def test_a_question_end_to_end_on_cube_clickhouse_and_redis(
    client: TestClient, container: Container
) -> None:
    role = SETTINGS.sources["dw_ch"].role
    assert role is not None
    events = _ask(client, container, _user(role))
    done = events[-1]
    assert done["outcome"] == "answered", events
    (result,) = [e for e in events if e["type"] == "result"]
    assert {row[0]: row[1] for row in result["rows"]} == _clickhouse_counts()
    assert result["chart"]["type"] in {"bar", "table"}
    (answer,) = [e["answer"] for e in events if e["type"] == "answer"]
    calculation = next(s for s in answer["sections"] if s["title"] == "How this was calculated")
    assert "rows read, from source `dw_ch`" in calculation["body"]  # EXPLAIN ran on ClickHouse

    again = _ask(client, container, _user(role), session_id=done["session_id"])
    (cache,) = [e for e in again if e["type"] == "cache"]
    assert cache["kind"] == "semantic"
    assert next(e for e in again if e["type"] == "result")["rows"] == result["rows"]

    pune = _ask(client, container, _user(INFRA.pune_user))
    assert not [e for e in pune if e["type"] == "cache"]  # another role: never the cached rows
    (pune_result,) = [e for e in pune if e["type"] == "result"]
    assert [row[0] for row in pune_result["rows"]] == ["Pune"]

    own = redis_cache(SETTINGS)  # the app's client belongs to the app's event loop
    try:
        assert await own.delete_prefix("") >= 2  # this run's keys only: its own prefix
    finally:
        await own.close()
