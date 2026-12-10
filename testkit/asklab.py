"""A scripted ask pipeline for tests (P3.11, reused by P6.1): the model scripted by purpose
(router, IR generation, follow-up deltas, answer composition), a fake compiler with fixed
rows, and stubs for EXPLAIN, behind the real container. ``Lab(settings, telemetry)``.

L2 (P5.1): the model's SQL is scripted too (``lab.sql``), and the source stub runs it by
returning ``lab.explain.result``. ``await lab.enable_l2()`` gives the container what L2 needs on
the in-memory source: a card index over the model, the seed's table objects in the catalog,
and the ClickHouse skill for the ``memory`` engine."""

import dataclasses
import json
from typing import Any, cast

from app.container import Container, build_container
from harness.config import Settings
from harness.core import (
    CompiledQuery,
    ExplainResult,
    FakeLlmClient,
    FakeQueryCompiler,
    InMemoryVectorStore,
    LlmRequest,
    Principal,
    PrincipalKind,
    QueryResult,
    ResultColumn,
    Role,
)
from harness.observability import Telemetry
from harness.query import Executor, Retriever, SourcePool, SqlGenerator, SqlLane
from harness.semantic import CardIndex, build_cards
from testkit.sessions import session_headers_now
from testkit.sqlgen import seed_objects

ASHA = Principal(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.VIEWER}),
    db_role="harness_ro",
)
RAVI = ASHA.model_copy(update={"subject_id": "u-ravi", "display_name": "Ravi"})

SHIPMENTS_BY_CHANNEL = {
    "metrics": ["shipments.shipment_count"],
    "dimensions": ["shipments.channel"],
    "filters": [],
    "time": None,
    "order_by": [],
    "limit": None,
    "version": 1,
}
ROWS: list[dict[str, str | int | float | bool | None]] = [
    {"shipments.channel": "app", "shipments.shipment_count": 120, "vehicles.vehicle_type": "van"},
    {"shipments.channel": "web", "shipments.shipment_count": 45, "vehicles.vehicle_type": "truck"},
]
ROUTES = {
    "shipments by channel": "L1",
    "now by vehicle type": "L0",
    "how are we doing": "clarify",
    "write me a poem": "out_of_scope",
    "list the last 20 shipments with their items": "L2",
    "list the 20 most recent orders with their customer names": "L2",
    "why did shipments drop": "L3",
    "average employee attendance": "L1",
    "revenue by city": "L1",
}
DELTA_EMPTY: dict[str, Any] = {
    "replace_metrics": None, "add_metrics": [], "remove_metrics": [],
    "replace_dimensions": None, "add_dimensions": [], "remove_dimensions": [],
    "set_filters": [], "remove_filters": [], "time": None, "period": None,
    "granularity": None, "clear_granularity": False, "clear_time": False,
    "order_by": None, "limit": None, "clear_limit": False,
}  # fmt: skip


def _router(request: LlmRequest) -> str:
    question = json.loads(request.messages[0].content)["message"]
    route = ROUTES[question]
    return json.dumps(
        {
            "route": route,
            "reason": f"routed {route}",
            "clarification": "Which measure do you mean?" if route == "clarify" else "",
            "injection": False,
        }
    )


def _ir(request: LlmRequest) -> str:
    prompt = request.messages[0].content
    if "employee attendance" in prompt:
        return json.dumps(
            {"status": "cannot_answer", "reason": "Attendance isn't modelled.", "query": None}
        )
    if "revenue by city" in prompt:
        query = {
            **SHIPMENTS_BY_CHANNEL,
            "metrics": ["orders.revenue"],
            "dimensions": ["customers.city"],
        }
        return json.dumps({"status": "ok", "reason": "Revenue per city.", "query": query})
    return json.dumps(
        {"status": "ok", "reason": "Shipments per channel.", "query": SHIPMENTS_BY_CHANNEL}
    )


def _delta(_: LlmRequest) -> str:
    delta = {**DELTA_EMPTY, "replace_dimensions": ["vehicles.vehicle_type"]}
    return json.dumps({"status": "ok", "reason": "By vehicle type instead.", "delta": delta})


RECENT_ORDERS_SQL = (
    "SELECT o.order_id AS order_id, o.order_date AS order_date, "
    "c.first_name || ' ' || c.last_name AS customer_name, o.total_amount AS total_amount "
    "FROM silver.order_summary AS o "
    "LEFT JOIN silver.customer_master AS c ON o.customer_id = c.customer_id "
    "ORDER BY o.order_date DESC LIMIT 20"
)
GOOD_SQL = json.dumps(
    {"status": "ok", "reason": "The 20 latest orders, newest first.", "sql": RECENT_ORDERS_SQL}
)
ORDER_ROWS = QueryResult(
    columns=(
        ResultColumn(name="order_id", native_type="String"),
        ResultColumn(name="order_date", native_type="Date"),
        ResultColumn(name="customer_name", native_type="Nullable(String)"),
        ResultColumn(name="total_amount", native_type="Decimal(12, 2)"),
    ),
    rows=(
        ("ORD-1042", "2026-11-30", "Meera Iyer", 1840.5),
        ("ORD-1041", "2026-11-29", "Kabir Shah", 620.0),
    ),
    truncated=False,
    elapsed_ms=4,
)
GOOD_ROWS_ANSWER = json.dumps(
    {
        "headline": "The latest order is ORD-1042, from Meera Iyer.",
        "key_findings": ["Order totals range from 620 to 1,840.5."],
        "breakdown": "",
        "trend": "",
        "follow_ups": [],
    }
)

GOOD_ANSWER = json.dumps(
    {
        "headline": "The app channel carries the most shipments.",
        "key_findings": ["App leads every other channel.", "Web follows."],
        "breakdown": "App is well ahead of web.",
        "trend": "",
        "follow_ups": ["How did this change month by month?"],
    }
)


class ExplainStub:
    """EXPLAIN with ``rows`` scanned; executes (L2) by returning ``result``."""

    def __init__(self) -> None:
        self.rows = 1000
        self.result = ORDER_ROWS
        self.executed: list[tuple[str, str | None, int]] = []
        """(statement, db_role, max_rows) of each execute."""

    @property
    def source_id(self) -> str:
        return "dw_ch"

    async def explain(self, query: CompiledQuery, principal: Principal) -> ExplainResult:
        return ExplainResult(estimated_rows_scanned=self.rows, plan="stub")

    async def execute(
        self, query: CompiledQuery, principal: Principal, max_rows: int, timeout_s: float
    ) -> QueryResult:
        self.executed.append((query.statement, principal.db_role, max_rows))
        return self.result


class PoolStub:
    def __init__(self, source: ExplainStub) -> None:
        self.source = source

    def get(self, source_id: str) -> ExplainStub:
        return self.source

    async def close(self) -> None:
        return None


class Lab:
    def __init__(
        self, settings: Settings, telemetry: Telemetry, compose: str = GOOD_ANSWER
    ) -> None:
        self.llm = FakeLlmClient(
            {
                "router": _router,
                "ir_generation": _ir,
                "ir_delta": _delta,
                "answer_composition": lambda _: self.compose,
                "sql_generation": lambda _: self.sql,
            }
        )
        self.compose = compose
        self.sql = GOOD_SQL
        self.compiler = FakeQueryCompiler(ROWS)
        self.explain = ExplainStub()
        base = build_container(settings, telemetry=telemetry, llm=self.llm)
        self.container: Container = dataclasses.replace(
            base,
            compiler=self.compiler,
            executor=Executor(self.compiler, top_n=3, max_bars=25, max_series=6, label_chars=12),
            source_pool=cast(SourcePool, PoolStub(self.explain)),
        )

    def headers(self, principal: Principal = ASHA) -> dict[str, str]:
        return session_headers_now(self.container, principal)

    async def enable_l2(self) -> None:
        """What L2 needs on the in-memory source: cards to retrieve from, the seed's tables in
        the catalog, and the ClickHouse skill standing in for the ``memory`` engine."""
        c = self.container
        model = await c.semantic.model()
        cards = CardIndex(InMemoryVectorStore())
        await cards.rebuild(build_cards(model))
        await seed_objects(catalog=c.stores.catalog)
        self.container = dataclasses.replace(
            c, retriever=Retriever(cards, None, c.settings.retrieval)
        )
        q = c.settings.query
        lane = SqlLane(
            SqlGenerator(
                self.llm,
                {"memory": c.skill_slots["sql-fallback-clickhouse"]},
                max_tokens=q.l2_max_tokens,
                max_rows=q.max_rows,
            ),
            c.stores.catalog,
            engines={"dw_ch": "memory"},
            max_tables=q.l2_schema_max_tables,
            max_columns=q.l2_schema_max_columns,
            max_rows=q.max_rows,
            timeout_s=q.l2_timeout_s,
            repair_max=q.repair_max,
        )
        self.container.__dict__["sql_lane"] = lane  # the cached property, set ahead
