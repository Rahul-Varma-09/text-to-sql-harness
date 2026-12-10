"""P3.5 CubeCompiler without Cube: IR-to-Cube-query snapshots, parameter inlining, and the
HTTP behaviour against a mocked API (security context, polling, refusals, result rows).
P5.3: the same for a Postgres source (the test-only ``pg_vehicles`` entity on ``dw_pg``),
whose Cube driver numbers its placeholders."""

import asyncio
import json
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest

from adapter_compiler_cube import CubeCompiler, inline_params, to_cube_query
from harness.core import (
    AccessDeniedError,
    FakeClock,
    Principal,
    PrincipalKind,
    QueryFailedError,
    QueryIR,
    QueryLimitExceededError,
    QueryPlan,
    Role,
    SourceUnavailableError,
)
from harness.query import Planner
from harness.semantic import YamlSemanticStore
from testkit.cube import with_postgres_model
from testkit.snapshots import assert_snapshot

REPO = Path(__file__).resolve().parents[4]
SNAPSHOT = Path(__file__).parent / "snapshots" / "cube_queries"
MODEL = asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load())
NOW = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)
PLANNER = Planner({"dw_ch": "clickhouse"}, FakeClock(NOW), max_rows=10_000, timezone="Asia/Kolkata")
SECRET = "test-secret-with-at-least-thirty-two-characters"
ENGINES = {"dw_ch": "clickhouse", "dw_pg": "postgres"}

CASES: dict[str, dict[str, Any]] = {
    "metric_only": {"metrics": ["orders.revenue"]},
    "by_city_last_month": {
        "metrics": ["orders.gross_order_value"],
        "dimensions": ["customers.city"],
        "time": {
            "dimension": "orders.order_date",
            "period": {"kind": "relative", "unit": "month", "count": 1},
        },
    },
    "monthly_trend_this_year": {
        "metrics": ["orders.order_count"],
        "time": {
            "dimension": "orders.order_date",
            "period": {"kind": "relative", "unit": "year", "count": 1, "include_current": True},
            "granularity": "month",
        },
    },
    "top_5_transporters": {
        "metrics": ["vehicles.vehicle_count"],
        "dimensions": ["vehicles.transporter"],
        "order_by": [{"member": "vehicles.vehicle_count", "direction": "desc"}],
        "limit": 5,
    },
    "text_and_boolean_filters": {
        "metrics": ["orders.order_count"],
        "filters": [
            {"member": "customers.city", "op": "in", "values": ["Pune", "Mumbai"]},
            {"member": "orders.order_status", "op": "not_equals", "values": ["Returned"]},
            {"member": "orders.is_cancelled", "op": "equals", "values": [False]},
            {"member": "orders.payment_method", "op": "contains", "values": ["card"]},
            {"member": "customers.segment", "op": "is_set"},
        ],
    },
    "number_and_metric_filters": {
        "metrics": ["orders.revenue"],
        "dimensions": ["customers.city"],
        "filters": [
            {"member": "orders.revenue", "op": "gt", "values": [100000]},
            {"member": "orders.discounts", "op": "between", "values": [10, 500.5]},
        ],
    },
    "time_filters": {
        "metrics": ["orders.order_count"],
        "filters": [
            {"member": "orders.order_date", "op": "gte", "values": ["2026-01-01"]},
            {
                "member": "orders.ordered_at",
                "op": "between",
                "values": ["2026-03-01", "2026-03-31"],
            },
            {"member": "customers.registered_at", "op": "equals", "values": ["2026-06-15"]},
        ],
    },
    "absolute_window_weekly": {
        "metrics": ["shipments.shipment_count"],
        "dimensions": ["shipments.channel"],
        "time": {
            "dimension": "orders.order_date",
            "period": {"kind": "absolute", "start": "2026-03-01", "end": "2026-03-31"},
            "granularity": "week",
        },
    },
}


POSTGRES_CASES: dict[str, dict[str, Any]] = {
    "pg_by_city": {
        "metrics": ["pg_vehicles.vehicle_count"],
        "dimensions": ["pg_vehicles.city"],
        "order_by": [{"member": "pg_vehicles.vehicle_count", "direction": "desc"}],
    },
    "pg_filtered_top_3": {
        "metrics": ["pg_vehicles.vehicle_count"],
        "dimensions": ["pg_vehicles.transporter"],
        "filters": [
            {"member": "pg_vehicles.status", "op": "in", "values": ["Active", "Idle"]},
            {"member": "pg_vehicles.city", "op": "not_equals", "values": ["Pune"]},
            {"member": "pg_vehicles.vehicle_type", "op": "contains", "values": ["truck"]},
        ],
        "limit": 3,
    },
}


def _postgres_model() -> Any:
    with tempfile.TemporaryDirectory() as scratch:
        directory = with_postgres_model(Path(scratch) / "model")
        return asyncio.run(YamlSemanticStore(directory).load())


PG_MODEL = _postgres_model()
PG_PLANNER = Planner(ENGINES, FakeClock(NOW), max_rows=10_000, timezone="Asia/Kolkata")


def _plan(name: str) -> QueryPlan:
    if name in POSTGRES_CASES:
        return PG_PLANNER.plan(QueryIR.model_validate(POSTGRES_CASES[name]), PG_MODEL)
    return PLANNER.plan(QueryIR.model_validate(CASES[name]), MODEL)


def test_ir_to_cube_query_snapshots(request: pytest.FixtureRequest) -> None:
    files = {
        f"{name}.json": json.dumps(to_cube_query(_plan(name)), indent=2, sort_keys=True) + "\n"
        for name in [*CASES, *POSTGRES_CASES]
    }
    assert_snapshot(request, SNAPSHOT, files)


def test_postgres_plans_name_their_engine() -> None:
    plan = _plan("pg_by_city")
    assert (plan.source_id, plan.source_engine) == ("dw_pg", "postgres")


@pytest.mark.parametrize(
    ("sql", "params", "expected"),
    [
        ("WHERE a = ? AND b > ?", ["Pune", 5], "WHERE a = 'Pune' AND b > 5"),
        ("WHERE a = ?", ["it's \\ odd"], "WHERE a = 'it\\'s \\\\ odd'"),
        ("WHERE a = '?' AND b = ?", ["x"], "WHERE a = '?' AND b = 'x'"),  # quoted ? kept
        ("SELECT `x?` FROM t WHERE c = ?", [True], "SELECT `x?` FROM t WHERE c = true"),
        ("WHERE a = 'it\\'s ?' AND b = ?", ["y"], "WHERE a = 'it\\'s ?' AND b = 'y'"),
        ("WHERE a IS ?", [None], "WHERE a IS NULL"),
    ],
)
def test_parameters_are_inlined_as_literals(sql: str, params: list[object], expected: str) -> None:
    assert inline_params(sql, params) == expected


@pytest.mark.parametrize(
    ("sql", "params", "expected"),
    [
        ("WHERE a = $1 AND b > $2", ["Pune", 5], "WHERE a = 'Pune' AND b > 5"),
        ("WHERE a = $1", ["it's \\ odd"], "WHERE a = 'it''s \\ odd'"),  # quotes double
        ("WHERE a IN ($2, $1) OR b = $1", ["x", "y"], "WHERE a IN ('y', 'x') OR b = 'x'"),
        ("WHERE a = '$1' AND b = $1", ["x"], "WHERE a = '$1' AND b = 'x'"),  # quoted $1 kept
        ('SELECT "x$1" FROM t WHERE c = $1', [True], 'SELECT "x$1" FROM t WHERE c = true'),
        ("WHERE a = 'it''s $1' AND b = $1", ["y"], "WHERE a = 'it''s $1' AND b = 'y'"),
        ("WHERE a = 'C:\\' AND b = $1", ["z"], "WHERE a = 'C:\\' AND b = 'z'"),  # no escape
        ("WHERE a = $10", [*range(9), "ten"], None),
        ("WHERE a IS $1", [None], "WHERE a IS NULL"),
    ],
)
def test_postgres_parameters_are_inlined_by_number(
    sql: str, params: list[object], expected: str | None
) -> None:
    if expected is None:  # $10 is the tenth parameter, not $1 then 0
        with pytest.raises(QueryFailedError, match="fewer placeholders"):
            inline_params(sql, params, "postgres")
        return
    assert inline_params(sql, params, "postgres") == expected


def test_postgres_placeholders_must_name_a_parameter() -> None:
    with pytest.raises(QueryFailedError, match="more placeholders"):
        inline_params("a = $1 AND b = $2", ["x"], "postgres")
    with pytest.raises(QueryFailedError, match="fewer placeholders"):
        inline_params("a = $2", ["x", "y"], "postgres")
    assert inline_params("a = ?", [], "postgres") == "a = ?"  # ? is an operator there


def test_placeholder_counts_must_match() -> None:
    with pytest.raises(QueryFailedError, match="more placeholders"):
        inline_params("a = ? AND b = ?", ["x"])
    with pytest.raises(QueryFailedError, match="fewer placeholders"):
        inline_params("a = ?", ["x", "y"])


# ------------------------------------------------------------------ HTTP, mocked


def _principal(
    db_role: str | None = "harness_ro", domains: frozenset[str] = frozenset()
) -> Principal:
    roles = {Role.VIEWER, *({Role.DOMAIN_HEAD} if domains else set())}
    return Principal(
        subject_id="u-7",
        kind=PrincipalKind.USER,
        display_name="Asha",
        roles=frozenset(roles),
        domains=domains,
        db_role=db_role,
    )


Handler = Callable[[httpx.Request], httpx.Response]


def _compiler(handler: Handler, timeout_s: float = 5) -> tuple[CubeCompiler, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    compiler = CubeCompiler(
        "http://cube.test/",
        SECRET,
        api_path="/cubejs-api/v1",
        timeout_s=timeout_s,
        clock=FakeClock(NOW),
        client=client,
    )
    return compiler, seen


async def test_compile_sends_the_security_context_and_inlines_cubes_sql() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/cubejs-api/v1/sql"
        sql = "SELECT city, count(*) FROM orders FINAL WHERE status = ? LIMIT 10001"
        return httpx.Response(200, json={"sql": {"sql": [sql, ["Delivered"]]}})

    compiler, seen = _compiler(handler)
    plan = _plan("by_city_last_month")
    compiled = await compiler.compile(plan, _principal(domains=frozenset({"sales"})))
    assert compiled.engine == "clickhouse"
    assert compiled.statement.endswith("WHERE status = 'Delivered' LIMIT 10001")
    assert compiled.native == to_cube_query(plan)
    (request,) = seen
    assert json.loads(request.content) == {"query": to_cube_query(plan)}
    claims = jwt.decode(
        request.headers["Authorization"],
        SECRET,
        algorithms=["HS256"],
        options={"verify_exp": False},
    )
    assert claims["db_role"] == "harness_ro"
    assert claims["groups"] == ["all_domains", "domain_sales"]
    assert claims["sub"] == "u-7"
    assert claims["exp"] - claims["iat"] == 10


async def test_compile_inlines_postgres_sql_by_number() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        sql = (
            'SELECT "pg_vehicles".city "pg_vehicles__city" FROM silver.sz_vehicle AS '
            '"pg_vehicles" WHERE ("pg_vehicles".status IN ($1, $2)) LIMIT 10001'
        )
        return httpx.Response(200, json={"sql": {"sql": [sql, ["Active", "O'Neil"]]}})

    compiler, _ = _compiler(handler)
    compiled = await compiler.compile(_plan("pg_filtered_top_3"), _principal())
    assert compiled.engine == "postgres"
    assert compiled.statement.endswith("IN ('Active', 'O''Neil')) LIMIT 10001")


async def test_no_database_role_is_refused_before_cube_is_asked() -> None:
    compiler, seen = _compiler(lambda _: httpx.Response(200, json={}))
    with pytest.raises(AccessDeniedError):
        await compiler.compile(_plan("metric_only"), _principal(db_role=None))
    with pytest.raises(AccessDeniedError):
        await compiler.execute(_plan("metric_only"), _principal(db_role=None))
    assert seen == []


async def test_execute_converts_rows_and_reports_truncation() -> None:
    plan = _plan("monthly_trend_this_year")  # no limit asked for: fetches 10001
    rows = [
        {
            "orders.order_date.month": f"2026-{m:02d}-01T00:00:00.000",
            "orders.order_count": str(m * 10),
        }
        for m in range(1, 4)
    ]
    body = {
        "data": rows,
        "annotation": {
            "measures": {"orders.order_count": {"type": "number"}},
            "dimensions": {},
            "timeDimensions": {"orders.order_date.month": {"type": "time"}},
        },
    }
    compiler, _ = _compiler(lambda _: httpx.Response(200, json=body))
    result = await compiler.execute(plan, _principal())
    assert [(c.name, c.native_type) for c in result.columns] == [
        ("orders.order_date.month", "time"),
        ("orders.order_count", "number"),
    ]
    assert result.rows[0] == ("2026-01-01T00:00:00.000", 10)
    assert not result.truncated

    small = plan.model_copy(update={"limit": 2, "fetch_limit": 3})
    cut = await compiler.execute(small, _principal())
    assert (len(cut.rows), cut.truncated) == (2, True)


async def test_continue_wait_is_polled_until_the_answer() -> None:
    answers = iter(
        [
            httpx.Response(200, json={"error": "Continue wait"}),
            httpx.Response(200, json={"error": "Continue wait"}),
            httpx.Response(200, json={"data": [{"orders.revenue": "12.5"}], "annotation": {}}),
        ]
    )
    compiler, seen = _compiler(lambda _: next(answers))
    result = await compiler.execute(_plan("metric_only"), _principal())
    assert result.rows == (("12.5",),)  # no annotation: left as Cube sent it
    assert len(seen) == 3
    assert len({r.headers["x-request-id"] for r in seen}) == 1  # one request, polled


async def test_waiting_past_the_timeout_stops() -> None:
    compiler, _ = _compiler(lambda _: httpx.Response(200, json={"error": "Continue wait"}), 0.05)
    with pytest.raises(QueryLimitExceededError):
        await compiler.execute(_plan("metric_only"), _principal())


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(403, json={"error": "Invalid token"}), AccessDeniedError),
        (
            httpx.Response(500, json={"error": "You requested hidden member: 'orders.revenue'"}),
            AccessDeniedError,
        ),
        (
            httpx.Response(500, json={"error": "the request names no known database role"}),
            AccessDeniedError,
        ),
        (httpx.Response(400, json={"error": "'orders.nope' not found"}), QueryFailedError),
        (httpx.Response(502, text="<html>bad gateway</html>"), QueryFailedError),
    ],
)
async def test_cubes_refusals_are_mapped(response: httpx.Response, error: type[Exception]) -> None:
    compiler, _ = _compiler(lambda _: response)
    with pytest.raises(error) as raised:
        await compiler.execute(_plan("metric_only"), _principal())
    assert "orders" not in str(raised.value)  # Cube's own text stays in the log


async def test_an_unreachable_cube_is_unavailable() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    compiler, _ = _compiler(down)
    with pytest.raises(SourceUnavailableError):
        await compiler.compile(_plan("metric_only"), _principal())


async def test_warm_asks_for_metadata_once_per_role() -> None:
    compiler, seen = _compiler(lambda _: httpx.Response(200, json={"cubes": []}))
    await compiler.warm(["harness_ro", "analyst_ro", "harness_ro"])
    assert [r.url.path for r in seen] == ["/cubejs-api/v1/meta"] * 2
    roles = [
        jwt.decode(
            r.headers["Authorization"], SECRET, algorithms=["HS256"], options={"verify_exp": False}
        )["db_role"]
        for r in seen
    ]
    assert roles == ["analyst_ro", "harness_ro"]


async def test_a_failed_warm_up_is_only_logged() -> None:
    compiler, _ = _compiler(lambda _: httpx.Response(500, json={"error": "boom"}))
    await compiler.warm(["harness_ro"])  # does not raise


def test_a_bridged_query_tells_cube_the_way_through() -> None:
    """Orders by vehicle type: neither entity reaches the other, shipments reaches both, and
    Cube finds no join path without being told it ("Can't find join path")."""
    plan = PLANNER.plan(
        QueryIR(metrics=("orders.revenue",), dimensions=("vehicles.vehicle_type",)), MODEL
    )
    query = to_cube_query(plan)
    assert query["joinHints"] == [["shipments", "orders"], ["shipments", "trips", "vehicles"]]
    assert query["measures"] == ["orders.revenue"]  # the bridge adds nothing to the result
    plain = PLANNER.plan(
        QueryIR(metrics=("orders.revenue",), dimensions=("customers.city",)), MODEL
    )
    assert "joinHints" not in to_cube_query(plain)
