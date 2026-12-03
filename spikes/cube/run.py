"""P2.12 Cube spike runner: golden questions, fan-out, security, ReplacingMergeTree, latency
and EXPLAIN cost, against Cube Core on the integration stack's ClickHouse seed.

    make infra-up && make infra-seed
    docker compose --env-file tests/infra/compose.env --env-file spikes/cube/spike.env \
        -f spikes/cube/compose.yaml up -d --wait --force-recreate
    uv run python spikes/cube/run.py            # writes spikes/cube/results.json

It creates a spike-only database and ClickHouse user, and drops both when it finishes.
"""

import json
import math
import statistics
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import clickhouse_connect
import httpx
import jwt
import yaml
from clickhouse_connect.driver.client import Client
from dotenv import dotenv_values

from testkit.seed import load_infra_env

HERE = Path(__file__).resolve().parent
ENV = dotenv_values(HERE / "spike.env")
INFRA = load_infra_env()
BASE = f"http://127.0.0.1:{ENV['T2S_CUBE_PORT']}/cubejs-api/v1"
SECRET = str(ENV["T2S_CUBE_API_SECRET"])
PUNE_USER = str(ENV["T2S_SPIKE_PUNE_USER"])
PUNE_PASSWORD = str(ENV["T2S_SPIKE_PUNE_PASSWORD"])
RO_USER = INFRA.ro_user
CH_SETTINGS = {"join_use_nulls": 1}  # as Cube's ClickHouse driver sets it
WARM_RUNS = 5
ANALYST = {"groups": ["analyst"], "db_role": RO_USER}

Row = dict[str, Any]


# ------------------------------------------------------------------ clients


def token(context: dict[str, Any]) -> str:
    return jwt.encode(context, SECRET, algorithm="HS256")


class CubeError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


def cube(
    path: str,
    query: dict[str, Any],
    context: dict[str, Any] | None = ANALYST,
    *,
    signed: str | None = None,
) -> Any:
    """POST a query; retries Cube's "Continue wait" with the same request id. ``signed``
    sends that token as it is (e.g. one signed with the wrong secret)."""
    headers = {"x-request-id": f"{uuid.uuid4()}-span-1"}
    if signed is not None:
        headers["Authorization"] = signed
    elif context is not None:
        headers["Authorization"] = token(context)
    for _ in range(60):
        response = httpx.post(f"{BASE}/{path}", json={"query": query}, headers=headers, timeout=120)
        body = response.json() if response.content else {}
        if body.get("error") == "Continue wait":
            continue
        if response.status_code >= 400 or "error" in body:
            raise CubeError(response.status_code, str(body.get("error", body)))
        return body
    raise CubeError(504, "still waiting after 60 polls")


def load(query: dict[str, Any], context: dict[str, Any] | None = ANALYST) -> list[Row]:
    return list(cube("load", query, context)["data"])


def admin() -> Client:
    return clickhouse_connect.get_client(
        host=INFRA.host,
        port=INFRA.ch_http_port,
        username=INFRA.ch_admin_user,
        password=INFRA.ch_admin_password,
        settings=CH_SETTINGS,
    )


def rows(client: Client, sql: str) -> list[Row]:
    result = client.query(sql)
    return [dict(zip(result.column_names, r, strict=True)) for r in result.result_rows]


# ------------------------------------------------------------------ comparing


def _norm(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, datetime | date):
        return value.isoformat()[:10]
    if isinstance(value, int | float | Decimal):
        return float(value)
    text = str(value)
    if len(text) >= 10 and text[4] == "-" and text[7] == "-" and text[:4].isdigit():
        return text[:10]  # Cube's '2026-01-01T00:00:00.000'
    try:
        return float(text)
    except ValueError:
        return text


def _close(a: Any, b: Any) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)
    return a == b


def same(cube_rows: list[Row], reference: list[Row], ordered: bool) -> tuple[bool, str]:
    keys = sorted(reference[0]) if reference else sorted(cube_rows[0]) if cube_rows else []
    as_tuples = lambda rs: [tuple(_norm(r.get(k)) for k in keys) for r in rs]  # noqa: E731
    got, want = as_tuples(cube_rows), as_tuples(reference)
    if not ordered:
        key = lambda t: tuple((x is None, str(x)) for x in t)  # noqa: E731
        got, want = sorted(got, key=key), sorted(want, key=key)
    if len(got) != len(want):
        return False, f"{len(got)} rows, expected {len(want)}"
    for g, w in zip(got, want, strict=True):
        if not all(_close(a, b) for a, b in zip(g, w, strict=True)):
            return False, f"row {g} != {w}"
    return True, f"{len(got)} rows match"


# ------------------------------------------------------------------ SQL, EXPLAIN, timing


def cube_sql(query: dict[str, Any]) -> str:
    """The SQL Cube would run, with its parameters inlined."""
    text, params = cube("sql", query)["sql"]["sql"]
    for value in params if isinstance(params, list) else params.values():
        literal = (
            value if isinstance(value, int | float) else "'" + str(value).replace("'", "\\'") + "'"
        )
        text = text.replace("?", str(literal), 1)
    return text


def explain_rows(client: Client, sql: str) -> dict[str, int]:
    """EXPLAIN ESTIMATE: rows ClickHouse expects to read, per table."""
    found: dict[str, int] = {}
    for r in rows(client, f"EXPLAIN ESTIMATE {sql}"):
        table = f"{r['database']}.{r['table']}"
        found[table] = found.get(table, 0) + int(r["rows"])
    return found


def timed(call: Callable[[], Any]) -> float:
    started = time.perf_counter()
    call()
    return (time.perf_counter() - started) * 1000


@dataclass
class Case:
    id: str
    kind: str
    question: str
    passed: bool
    detail: str
    cube_cold_ms: float | None = None
    cube_warm_ms: float | None = None
    clickhouse_ms: float | None = None
    explain_rows: dict[str, int] = field(default_factory=dict)
    sql: str = ""


def run_case(client: Client, kind: str, spec: dict[str, Any]) -> Case:
    query = spec["query"]
    ordered = "order" in query and "limit" in query
    try:
        started = time.perf_counter()
        got = load(query)
        cold = (time.perf_counter() - started) * 1000
        warm = statistics.median(timed(lambda: load(query)) for _ in range(WARM_RUNS))
        sql = cube_sql(query)
        direct = statistics.median(timed(lambda: client.query(sql)) for _ in range(WARM_RUNS))
        explained = explain_rows(client, sql)
    except CubeError as exc:
        return Case(spec["id"], kind, spec["question"], False, str(exc))
    want = rows(client, spec["reference"])
    passed, detail = same(got, want, ordered)
    if kind == "fanout":
        naive = rows(client, spec["naive"])
        overcounts, _ = same(naive, want, ordered)
        detail += "; the plain join " + ("gives the same answer" if overcounts else "overcounts")
    return Case(
        spec["id"], kind, spec["question"], passed, detail, cold, warm, direct, explained, sql
    )


# ------------------------------------------------------------------ security and RMT checks


@contextmanager
def spike_database(client: Client) -> Iterator[None]:
    """spike_cube.vehicles: silver.sz_vehicle with 5 newer, unmerged versions; a user whose
    ClickHouse row policy shows only Pune."""
    statements = [
        "CREATE DATABASE IF NOT EXISTS spike_cube",
        "CREATE TABLE spike_cube.vehicles AS silver.sz_vehicle",
        "SYSTEM STOP MERGES spike_cube.vehicles",
        "INSERT INTO spike_cube.vehicles SELECT * FROM silver.sz_vehicle",
        "INSERT INTO spike_cube.vehicles SELECT * REPLACE (event_ts + INTERVAL 1 DAY AS event_ts,"
        " 'status_9' AS status) FROM silver.sz_vehicle ORDER BY vehicle_id LIMIT 5",
        f"CREATE USER {PUNE_USER} IDENTIFIED WITH sha256_password BY '{PUNE_PASSWORD}'"
        " SETTINGS readonly = 2",
        f"GRANT SELECT ON spike_cube.* TO {PUNE_USER}, {RO_USER}",
        "CREATE ROW POLICY spike_pune_only ON spike_cube.vehicles"
        f" USING city = 'Pune' TO {PUNE_USER}",
        "CREATE ROW POLICY spike_all_rows ON spike_cube.vehicles"
        f" USING 1 TO ALL EXCEPT {PUNE_USER}",
    ]
    teardown = [
        "DROP ROW POLICY IF EXISTS spike_pune_only ON spike_cube.vehicles",
        "DROP ROW POLICY IF EXISTS spike_all_rows ON spike_cube.vehicles",
        f"DROP USER IF EXISTS {PUNE_USER}",
        "DROP DATABASE IF EXISTS spike_cube SYNC",
    ]
    for statement in teardown:
        client.command(statement)
    try:
        for statement in statements:
            client.command(statement)
        yield
    finally:
        for statement in teardown:
            client.command(statement)


def expect_denied(call: Callable[[], Any]) -> tuple[bool, str]:
    try:
        result = call()
    except CubeError as exc:
        return True, f"refused: {exc}"
    if isinstance(result, list) and not result:
        return True, "no rows"
    return False, f"answered: {result}"


def security_cases(client: Client) -> list[Case]:
    count_by_city = {"measures": ["vehicles.vehicle_count"], "dimensions": ["vehicles.city"]}
    pune_truth = rows(client, "SELECT count() AS n FROM silver.sz_vehicle WHERE city = 'Pune'")[0][
        "n"
    ]
    cases: list[Case] = []

    def add(id_: str, question: str, outcome: tuple[bool, str]) -> None:
        cases.append(Case(id_, "security", question, *outcome))

    add("s01", "No token: refused", expect_denied(lambda: load(count_by_city, context=None)))
    forged_token = jwt.encode(ANALYST, "wrong" * 8, algorithm="HS256")
    add(
        "s02",
        "Token signed with another secret: refused",
        expect_denied(lambda: cube("load", count_by_city, signed=forged_token)["data"]),
    )
    add(
        "s03",
        "A user in no group sees nothing",
        expect_denied(lambda: load(count_by_city, {"groups": [], "db_role": RO_USER})),
    )
    add(
        "s04",
        "Sales users can't read operations cubes",
        expect_denied(lambda: load(count_by_city, {"groups": ["sales"], "db_role": RO_USER})),
    )
    add(
        "s05",
        "Operations users can't reach sales cubes through a join",
        expect_denied(
            lambda: load(
                {"measures": ["shipments.shipment_count"], "dimensions": ["orders.order_status"]},
                {"groups": ["operations"], "db_role": RO_USER},
            )
        ),
    )

    city = load(count_by_city, {"groups": ["ops_city"], "city": "Pune", "db_role": RO_USER})
    ok = [(r["vehicles.city"], int(r["vehicles.vehicle_count"])) for r in city] == [
        ("Pune", pune_truth)
    ]
    add(
        "s06",
        "A city-scoped user sees only their city (Cube row filter from the JWT)",
        (ok, f"got {city}, expected Pune: {pune_truth}"),
    )
    forged = load(
        {
            **count_by_city,
            "filters": [{"member": "vehicles.city", "operator": "equals", "values": ["Delhi"]}],
        },
        {"groups": ["ops_city"], "city": "Pune", "db_role": RO_USER},
    )
    add("s07", "...and can't widen it with their own filter", (forged == [], f"got {forged}"))

    final_by_city = {
        "measures": ["rmt_vehicles_final.vehicle_count"],
        "dimensions": ["rmt_vehicles_final.city"],
    }
    as_role = load(final_by_city, {"groups": ["analyst"], "db_role": PUNE_USER})
    cities = {r["rmt_vehicles_final.city"] for r in as_role}
    add(
        "s08",
        "The request runs as its database role: ClickHouse's row policy applies",
        (cities == {"Pune"}, f"cities seen as {PUNE_USER}: {sorted(cities)}"),
    )
    as_ro = {r["rmt_vehicles_final.city"] for r in load(final_by_city)}
    add(
        "s09",
        "...and a role without that policy sees every city",
        (len(as_ro) > 1, f"cities seen as {RO_USER}: {len(as_ro)}"),
    )
    add(
        "s10",
        "A token without a database role is refused",
        expect_denied(lambda: load(count_by_city, {"groups": ["analyst"]})),
    )
    add(
        "s11",
        "A token naming an unknown database role is refused",
        expect_denied(lambda: load(count_by_city, {"groups": ["analyst"], "db_role": "default"})),
    )
    return cases


def rmt_cases(client: Client) -> list[Case]:
    truth = rows(client, "SELECT count() AS n FROM silver.sz_vehicle")[0]["n"]
    plain = int(
        load({"measures": ["rmt_vehicles_plain.vehicle_count"]})[0][
            "rmt_vehicles_plain.vehicle_count"
        ]
    )
    final = int(
        load({"measures": ["rmt_vehicles_final.vehicle_count"]})[0][
            "rmt_vehicles_final.vehicle_count"
        ]
    )
    return [
        # the risk, confirmed: a plain table reference counts every unmerged version
        Case(
            "r01",
            "rmt",
            "sql_table on a ReplacingMergeTree counts unmerged versions twice",
            plain == truth + 5,
            f"counted {plain}; {truth} vehicles exist, 5 with a newer version",
        ),
        Case(
            "r02",
            "rmt",
            "sql: SELECT * FROM ... FINAL counts each vehicle once",
            final == truth,
            f"counted {final}, {truth} vehicles exist",
        ),
    ]


# ------------------------------------------------------------------ main


def main() -> None:
    spec = yaml.safe_load((HERE / "golden.yaml").read_text())
    client = admin()
    cases = [run_case(client, "golden", g) for g in spec["golden"]]
    cases += [run_case(client, "fanout", f) for f in spec["fanout"]]
    with spike_database(client):
        cases += rmt_cases(client)
        cases += security_cases(client)
    (HERE / "results.json").write_text(
        json.dumps([asdict(c) for c in cases], indent=2, default=str)
    )

    for kind in ("golden", "fanout", "rmt", "security"):
        group = [c for c in cases if c.kind == kind]
        print(f"{kind}: {sum(c.passed for c in group)}/{len(group)} passed")
        for c in group:
            if not c.passed:
                print(f"  FAIL {c.id} {c.question}: {c.detail}")
    timed_cases = [c for c in cases if c.cube_cold_ms is not None]
    for name in ("cube_cold_ms", "cube_warm_ms", "clickhouse_ms"):
        values = sorted(getattr(c, name) for c in timed_cases)
        p95 = values[min(len(values) - 1, math.ceil(0.95 * len(values)) - 1)]
        print(f"{name}: p50 {statistics.median(values):.1f}  p95 {p95:.1f}  max {values[-1]:.1f}")


if __name__ == "__main__":
    main()
