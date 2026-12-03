"""A scripted ask pipeline for tests (P3.11, reused by P6.1): the model scripted by purpose
(router, IR generation, follow-up deltas, answer composition), a fake compiler with fixed
rows, and stubs for EXPLAIN, behind the real container. ``Lab(settings, telemetry)``."""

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
    LlmRequest,
    Principal,
    PrincipalKind,
    Role,
)
from harness.observability import Telemetry
from harness.query import Executor, SourcePool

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
    def __init__(self) -> None:
        self.rows = 1000

    async def explain(self, query: CompiledQuery, principal: Principal) -> ExplainResult:
        return ExplainResult(estimated_rows_scanned=self.rows, plan="stub")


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
            }
        )
        self.compose = compose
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
        return {"Authorization": f"Bearer {self.container.tokens.issue(principal)}"}
