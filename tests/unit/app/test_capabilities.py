"""P6.1 the built-in tools over the real container (scripted model, fake compiler): each
handler called through the registry with a contract input returns a contract output, and
acts as the caller (their conversations only)."""

import asyncio
import dataclasses
from datetime import date
from typing import Any

import pytest

from app.container import build_container
from harness.config import Settings
from harness.core import (
    AbsoluteRange,
    AccessDeniedError,
    FakeQueryCompiler,
    InMemoryCatalogStore,
    InMemoryStores,
    NotFoundError,
    Principal,
    PrincipalKind,
    QueryFailedError,
    QueryPlan,
    QueryResult,
)
from harness.governance import Decision, LeftoversOutput, ObjectOutput, Reason, ToolContext
from harness.insights import ExplainError
from harness.observability import Telemetry
from harness.query import Executor
from testkit.asklab import ASHA, RAVI, Lab
from testkit.catalogs import ingested_catalog
from testkit.leftovers import CODE_GROUP, CONTACT_NUMBER, LEFTOVER_SUBJECTS, PHONE, seed_leftovers
from testkit.seed import fake_tables


async def call(lab: Lab, name: str, args: dict[str, Any], *, principal: Any = ASHA) -> Any:
    """As the gateway will: validate the input, run the handler, check the output."""
    tool = lab.container.capabilities.get(name)
    output = await tool.handler(
        tool.spec.input_model.model_validate(args), ToolContext(principal=principal, call_id="c1")
    )
    assert isinstance(output, tool.spec.output_model)
    return output


@pytest.fixture
def lab(settings: Settings, telemetry: Telemetry) -> Lab:
    return Lab(settings, telemetry)


def test_the_container_serves_a_frozen_registry_of_the_builtin_tools(lab: Lab) -> None:
    registry = lab.container.capabilities
    assert registry.frozen
    assert registry is lab.container.capabilities  # built once per container
    assert len(registry.names()) == 12


async def test_ask_answers_with_rows_sql_and_the_query(lab: Lab) -> None:
    out = await call(lab, "query.ask", {"question": "shipments by channel"})
    assert (out.outcome, out.turn) == ("answered", 1)
    assert out.headline == "The app channel carries the most shipments."
    assert [c.name for c in out.columns] == ["shipments.channel", "shipments.shipment_count"]
    assert out.rows == (("app", 120), ("web", 45))
    assert out.sql
    assert out.query is not None
    assert out.query.dimensions == ("shipments.channel",)
    assert out.sections


async def test_ask_follows_up_in_the_same_conversation(lab: Lab) -> None:
    first = await call(lab, "query.ask", {"question": "shipments by channel"})
    then = await call(
        lab, "query.ask", {"question": "now by vehicle type", "session_id": first.session_id}
    )
    assert (then.session_id, then.turn) == (first.session_id, 2)
    assert then.query is not None
    assert then.query.dimensions == ("vehicles.vehicle_type",)


async def test_ask_never_closes_a_question_still_being_answered(lab: Lab) -> None:
    """An L3 question's agent is handed the user's conversation while that question is still
    open there: asking in it gets the agent a conversation of its own, the user's turn stays
    open, and neither the agent's conversation nor its questions show in the user's history."""
    memory = lab.container.memory
    state = await memory.ask(await memory.start(ASHA), ASHA, "why did shipments drop")
    agent = ASHA.model_copy(
        update={
            "subject_id": "agent-analyst",
            "kind": PrincipalKind.AGENT,
            "on_behalf_of": ASHA.subject_id,
        }
    )
    out = await call(
        lab,
        "query.ask",
        {"question": "shipments by channel", "session_id": state.session_id},
        principal=agent,
    )
    assert out.outcome == "answered"
    assert out.session_id != state.session_id
    still = await memory.load(state.session_id, ASHA)
    assert [(t.question, t.status) for t in still.turns] == [("why did shipments drop", "open")]
    assert [h.session_id for h in await memory.history(ASHA, limit=10)] == [state.session_id]


@pytest.mark.parametrize(
    ("question", "outcome", "message"),
    [
        ("how are we doing", "clarify", "Which measure do you mean?"),
        ("write me a poem", "out_of_scope", "company's data"),
        ("average employee attendance", "cannot_answer", "Attendance isn't modelled."),
    ],
)
async def test_ask_says_why_when_it_doesnt_answer(
    lab: Lab, question: str, outcome: str, message: str
) -> None:
    out = await call(lab, "query.ask", {"question": question})
    assert out.outcome == outcome
    assert message in out.message
    assert out.rows == ()


async def test_a_conversation_is_read_by_its_owner_only(lab: Lab) -> None:
    first = await call(lab, "query.ask", {"question": "shipments by channel"})
    out = await call(lab, "query.conversation", {"session_id": first.session_id})
    (turn,) = out.turns
    assert (turn.number, turn.question, turn.status, turn.rows) == (
        1,
        "shipments by channel",
        "answered",
        2,
    )
    with pytest.raises(AccessDeniedError):
        await call(lab, "query.conversation", {"session_id": first.session_id}, principal=RAVI)


async def test_semantic_search_and_describe(lab: Lab) -> None:
    await lab.container.cards.refresh()
    hits = (await call(lab, "semantic.search", {"text": "revenue", "kind": "metric"})).hits
    assert hits
    assert all(h.kind == "metric" for h in hits)
    assert "orders.revenue" in {h.ref for h in hits}
    member = await call(lab, "semantic.describe", {"ref": "orders.revenue"})
    assert (member.kind, member.entity, member.aggregation, member.format) == (
        "metric",
        "orders",
        "sum",
        "currency",
    )
    dimension = await call(lab, "semantic.describe", {"ref": "vehicles.city"})
    assert (dimension.kind, dimension.type, dimension.aggregation) == ("dimension", "string", None)
    with pytest.raises(NotFoundError):
        await call(lab, "semantic.describe", {"ref": "orders.nothing"})


MEERA = ASHA.model_copy(update={"subject_id": "u-meera", "db_role": "meera_ro"})  # not allowed


REVENUE_BY_PAYMENT = {
    "metric": "orders.revenue",
    "time": "orders.order_date",
    "current": {"kind": "absolute", "start": "2026-11-23", "end": "2026-11-29"},
    "dimensions": ["orders.payment_method"],
}


class ByPeriod(FakeQueryCompiler):
    """Answers each query with the rows for the first day of its period."""

    def __init__(self, rows: dict[date, list[dict[str, Any]]]) -> None:
        super().__init__()
        self.by_start = rows
        self.principals: list[str] = []

    async def execute(self, plan: QueryPlan, principal: Principal) -> QueryResult:
        self.principals.append(principal.subject_id)
        assert plan.ir.time is not None
        period = plan.ir.time.period
        assert isinstance(period, AbsoluteRange)
        self._rows = [r for r in self.by_start[period.start] if set(plan.ir.dimensions) <= set(r)]
        if not plan.ir.dimensions:
            rows = self.by_start[period.start]
            self._rows = [{"orders.revenue": sum(r["orders.revenue"] for r in rows)}]
        return await super().execute(plan, principal)


async def test_explain_change_runs_as_the_caller(lab: Lab) -> None:
    week = {"orders.payment_method": "UPI"}, {"orders.payment_method": "Card"}
    compiler = ByPeriod(
        {
            date(2026, 11, 16): [
                week[0] | {"orders.revenue": 500},
                week[1] | {"orders.revenue": 300},
            ],
            date(2026, 11, 23): [
                week[0] | {"orders.revenue": 200},
                week[1] | {"orders.revenue": 320},
            ],
        }
    )
    lab.container = dataclasses.replace(
        lab.container,
        compiler=compiler,
        executor=Executor(compiler, top_n=3, max_bars=25, max_series=6, label_chars=12),
    )
    out = await call(lab, "insights.explain_change", REVENUE_BY_PAYMENT)
    assert (out.baseline_start, out.baseline_end) == ("2026-11-16", "2026-11-22")
    assert (out.baseline, out.current, out.change) == (800, 520, -280)
    (b,) = out.breakdowns
    assert [(s.label, s.change) for s in b.segments] == [("UPI", -300), ("Card", 20)]
    assert len(out.evidence) == 4
    assert set(compiler.principals) == {ASHA.subject_id}  # the caller, not the sweep
    with pytest.raises(QueryFailedError, match="role_not_allowed"):  # under the caller's role
        await call(lab, "insights.explain_change", REVENUE_BY_PAYMENT, principal=MEERA)
    assert "UPI -300" in out.summary


async def test_explain_change_refuses_what_doesnt_split(lab: Lab) -> None:
    with pytest.raises(ExplainError, match="is a time"):
        await call(
            lab,
            "insights.explain_change",
            {
                "metric": "orders.revenue",
                "time": "orders.order_date",
                "current": {"kind": "relative", "unit": "week", "count": 1},
                "dimensions": ["orders.order_date"],
            },
        )


# the seed's vehicle table ingested, once, outside the per-test timeout
VEHICLES = asyncio.run(ingested_catalog(fake_tables(["silver.sz_vehicle"])))


class _Stores(InMemoryStores):
    def __init__(self, catalog: InMemoryCatalogStore) -> None:
        super().__init__()
        self._catalog = catalog


async def test_catalog_describe_object(settings: Settings, telemetry: Telemetry) -> None:
    container = build_container(settings, telemetry=telemetry, stores=_Stores(VEHICLES))
    tool = container.capabilities.get("catalog.describe_object")
    args = tool.spec.input_model.model_validate(
        {"source_id": "dw_ch", "object": "silver.sz_vehicle"}
    )
    out = await tool.handler(args, ToolContext(principal=ASHA, call_id="c1"))
    assert isinstance(out, ObjectOutput)
    assert out.object == "silver.sz_vehicle"
    by_name = {c.name: c for c in out.columns}
    assert "city" in by_name
    assert by_name["city"].distinct
    assert by_name["city"].top_values  # data: the gateway masks it (P6.2)
    missing = tool.spec.input_model.model_validate({"source_id": "dw_ch", "object": "silver.nope"})
    with pytest.raises(NotFoundError):
        await tool.handler(missing, ToolContext(principal=ASHA, call_id="c2"))


async def test_catalog_leftovers(settings: Settings, telemetry: Telemetry) -> None:
    """P9.7: what ingestion left unsettled, highest impact x uncertainty first; stale and
    settled artifacts left out; data values apart, in the field the gateway masks."""
    catalog = InMemoryCatalogStore()
    ids = await seed_leftovers(catalog)
    before = {a.artifact_id: a.version for a in await catalog.list_artifacts("dw_ch")}
    container = build_container(settings, telemetry=telemetry, stores=_Stores(catalog))
    tool = container.capabilities.get("catalog.leftovers")
    ctx = ToolContext(principal=ASHA, call_id="c1")
    out = await tool.handler(tool.spec.input_model.model_validate({"source_id": "dw_ch"}), ctx)
    assert isinstance(out, LeftoversOutput)
    assert out.total == len(LEFTOVER_SUBJECTS)
    assert tuple(i.subject for i in out.items) == LEFTOVER_SUBJECTS
    assert [i.priority for i in out.items] == sorted((i.priority for i in out.items), reverse=True)
    by_subject = {i.subject: i for i in out.items}
    assert by_subject[CODE_GROUP].artifact_id == ids[CODE_GROUP]
    assert by_subject[CODE_GROUP].version == 1
    assert by_subject[CODE_GROUP].payload["group"] == "id"
    contact = by_subject[CONTACT_NUMBER]
    assert PHONE not in contact.model_dump_json(exclude={"examples"})  # values only in examples
    assert PHONE in contact.examples
    assert contact.evidence[0].detail == "all 20 sampled values are numbers"
    assert "input_hash" not in out.items[-1].payload
    assert out.items[-1].evidence[0].detail == "model: small"
    only = {"source_id": "dw_ch", "kind": "column_group", "statuses": ["provisional"]}
    narrowed = await tool.handler(tool.spec.input_model.model_validate(only), ctx)
    assert isinstance(narrowed, LeftoversOutput)
    assert [i.subject for i in narrowed.items] == [CODE_GROUP]
    with pytest.raises(NotFoundError):
        await tool.handler(tool.spec.input_model.model_validate({"source_id": "nope"}), ctx)
    after = {a.artifact_id: a.version for a in await catalog.list_artifacts("dw_ch")}
    assert before == after  # reading changes nothing


# ------------------------------------------------------------------ through the gateway (P6.2)


async def test_the_container_gateway_serves_the_builtin_tools(lab: Lab) -> None:
    issued = await lab.container.tool_tokens.issue(
        ASHA, frozenset({"query.*"}), budget_units=10, by=ASHA, ttl_s=300
    )
    token = issued.token
    gateway = lab.container.gateway
    assert gateway.registry is lab.container.capabilities
    result = await gateway.call(token, "query.ask", {"question": "shipments by channel"})
    assert (result.decision, result.units, result.remaining_units) == (Decision.ALLOWED, 5, 5)
    assert result.output is not None
    assert result.output["headline"] == "The app channel carries the most shipments."
    viewer_only = await gateway.call(token, "semantic.search", {"text": "revenue"})
    assert viewer_only.reason is Reason.NOT_IN_SCOPE
    entries = await lab.container.stores.audit.entries(action_prefix="governance.tool")
    assert [e.subject for e in entries] == ["semantic.search", "query.ask"]  # newest first
    assert lab.container.settings.governance.delegation_max_depth == 2
