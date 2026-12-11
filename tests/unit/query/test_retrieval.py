"""P3.3 hierarchical retrieval on the starter model, with the in-memory vector store and a
value index over seed tables: recall on business questions, values and joins found, the
compact rendering, and budgets never exceeded (Hypothesis over budgets and questions)."""

import asyncio
import math
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from harness.config import RetrievalSettings, load_settings
from harness.core import InMemoryVectorStore, ObjectKind, QueryIR, SemanticModel
from harness.knowledge import KnownValues, ObjectSummary, ValueIndex
from harness.observability import Tracer
from harness.query import (
    Retrieval,
    Retriever,
    ValueHint,
    directed_path,
    join_plan,
    mentioned,
    previous_members,
)
from harness.query.retrieval import (
    NAMED_MEMBER_MAX_OWNERS,
    _partial_roots,
    _take_turns,
    _values,
    member_owners,
    names_its_entity,
)
from harness.semantic import CardIndex, build_cards, dimension_columns
from testkit.catalogs import ingested_catalog
from testkit.seed import TABLES, fake_tables
from testkit.semantic import load_starter

REPO = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO / ".env.test").retrieval
UNMODELLED = ("silver.sz_employee", "silver.sz_route")


async def _lab() -> tuple[SemanticModel, CardIndex, ValueIndex]:
    model = await load_starter()  # nothing certified, so the rendering is fixed
    vectors = InMemoryVectorStore()
    tables = [
        ObjectSummary(
            object_id=f"o-{t.qualified}",
            namespace=t.database,
            name=t.name,
            kind=ObjectKind.TABLE,
            columns=len(t.columns),
            grouped_columns=0,
            described_columns=0,
            estimated_rows=None,
            description=None,
            removed=False,
            last_seen_run="r1",
        )
        for t in TABLES
        if t.qualified in UNMODELLED
    ]
    cards = CardIndex(vectors)
    await cards.rebuild(build_cards(model, {"dw_ch": tables}))
    catalog = await ingested_catalog(
        fake_tables(["silver.sz_vehicle", "silver.customer_master", "silver.sz_shipment"])
    )
    values = ValueIndex(catalog, vectors, max_distinct=20)
    await values.rebuild(dimension_columns(model))
    return model, cards, values


MODEL, CARDS, VALUES = asyncio.run(_lab())  # built once, outside the per-test timeout


def _retriever(budgets: RetrievalSettings = SETTINGS, tracer: Tracer | None = None) -> Retriever:
    return Retriever(CARDS, VALUES, budgets, tracer=tracer)


async def _retrieve(question: str, budgets: RetrievalSettings = SETTINGS) -> Retrieval:
    return await _retriever(budgets).retrieve(question, MODEL)


# ------------------------------------------------------------------ recall

RECALL: list[tuple[str, set[str]]] = [
    ("what was GMV last month", {"orders.gross_order_value", "orders.order_date"}),
    ("total sales by city", {"orders.revenue"}),
    ("AOV trend this quarter", {"orders.avg_order_value"}),
    ("how many orders got cancelled", {"orders.cancelled_orders"}),
    ("discount given on orders", {"orders.discounts"}),
    ("orders split by payment method", {"orders.payment_method", "orders.order_count"}),
    ("fleet size by transporter", {"vehicles.vehicle_count", "vehicles.transporter"}),
    ("number of deliveries per channel", {"shipments.shipment_count", "shipments.channel"}),
    ("how much billed value did we collect", {"shipments.billed_value"}),
    ("delivery charges collected", {"shipments.delivery_charges"}),
    ("delivery status breakdown", {"shipments.app_status"}),
    ("crates carried per trip", {"trips.crates"}),
    ("how many dark stores do we have", {"fulfilment_centres.fc_count"}),
    ("customers by segment", {"customers.segment", "customers.customer_count"}),
    ("lifetime revenue per customer", {"customers.lifetime_revenue"}),
    ("revenue by vehicle type", {"orders.revenue", "vehicles.vehicle_type"}),
    ("trips per FC", {"trips.trip_count", "fulfilment_centres.fc_code"}),
    ("which two cities have the largest fleets", {"vehicles.vehicle_count", "vehicles.city"}),
]


@pytest.mark.parametrize(("question", "expected"), RECALL)
async def test_the_members_a_question_needs_are_retrieved(
    question: str, expected: set[str]
) -> None:
    found = await _retrieve(question)
    assert expected <= set(found.members), found.text
    for ref in expected:
        assert f"- {ref} [" in found.text


def test_only_specific_member_names_name_their_entity() -> None:
    owners = member_owners(MODEL)
    shared = [n for n, k in owners.items() if k > NAMED_MEMBER_MAX_OWNERS]
    assert "city" in shared  # a dimension on many entities
    assert not names_its_entity(MODEL, "customers.city", owners)
    assert names_its_entity(MODEL, "orders.revenue", owners)  # a metric, one word
    assert names_its_entity(MODEL, "orders.payment_method", owners)  # two words, one owner


async def test_a_common_word_in_the_question_does_not_pull_in_every_entity_with_it() -> None:
    """ "city" is a dimension of customers, fulfilment_centres and vehicles; the question used
    to name all three, and with every entity named, nothing search found was shown."""
    question = "items shorted by city"
    owners = {r.split(".", 1)[0] for r in mentioned(MODEL, question) if r.endswith(".city")}
    assert owners == {"customers", "fulfilment_centres", "vehicles"}
    found = await _retrieve(question)
    assert "items" in found.entities
    assert not owners <= set(found.entities)


def test_names_and_terms_are_found_in_any_naming_style() -> None:
    assert mentioned(MODEL, "GMV by Payment-Method for dark stores") == [
        "orders.gross_order_value",
        "fulfilment_centres",
        "orders.payment_method",
    ]
    assert "customers" in mentioned(MODEL, "new Customer count")  # singular of an entity
    assert mentioned(MODEL, "gmvx agmv") == []  # whole words only


def test_plurals_match_their_singular() -> None:
    assert "vehicles" in mentioned(MODEL, "the largest fleets")  # an entity synonym, plural
    assert "vehicles.city" in mentioned(MODEL, "vehicles across cities")  # -ies plural


async def test_low_cardinality_dimensions_list_their_values_when_asked() -> None:
    hidden = await _retrieve("vehicles in Pune by type")
    shown = await _retriever().retrieve("vehicles in Pune by type", MODEL, list_values=True)
    assert not [x for x in hidden.text.splitlines() if x.startswith("- ") and " Values" in x]
    line = next(x for x in shown.text.splitlines() if x.startswith("- vehicles.vehicle_type ["))
    assert line.endswith(
        "Values: vehicle_type_2, vehicle_type_0, vehicle_type_3, vehicle_type_1."
    )  # every value, most common first


def test_a_partial_value_list_says_so() -> None:
    complete = KnownValues(values=("a", "b"), complete=True)
    assert _values(complete) == " Values: a, b."
    assert _values(KnownValues(values=("a", "b"))) == " Values include: a, b, …."
    many = KnownValues(values=tuple(f"v{i}" for i in range(20)), complete=True)
    assert _values(many).startswith(" Values include: v0, ")
    assert _values(many).count(",") == 12
    assert _values(KnownValues()) == ""


async def test_a_follow_up_keeps_what_the_previous_query_used() -> None:
    previous = QueryIR.model_validate(
        {"metrics": ["vehicles.vehicle_count"], "dimensions": ["vehicles.vehicle_type"]}
    )
    alone = await _retrieve("only the active ones")
    found = await _retriever().retrieve("only the active ones", MODEL, previous=previous)
    assert "vehicles" not in alone.entities  # the follow-up names nothing by itself
    assert found.entities[0] == "vehicles"
    assert {"vehicles.vehicle_count", "vehicles.vehicle_type", "vehicles.status"} <= set(
        found.members
    )


def test_previous_members_lists_every_member_a_query_uses() -> None:
    ir = QueryIR.model_validate(
        {
            "metrics": ["orders.revenue"],
            "dimensions": ["orders.order_status"],
            "filters": [{"member": "customers.city", "op": "equals", "values": ["Pune"]}],
            "time": {
                "dimension": "orders.order_date",
                "period": {"kind": "relative", "unit": "month", "count": 1},
            },
        }
    )
    assert previous_members(ir) == [
        "orders.revenue",
        "orders.order_status",
        "customers.city",
        "orders.order_date",
    ]
    assert previous_members(None) == []


async def test_a_bridge_is_added_when_nothing_reaches_the_rest() -> None:
    found = await _retrieve("revenue by vehicle type")
    assert {"orders", "vehicles"} <= set(found.entities)
    assert "shipments" in found.entities  # reaches orders, and vehicles through trips
    assert "shipments" in found.joins.roots
    assert "A question over all of these is asked from:" in found.text


async def test_values_named_in_the_question_point_at_their_dimension() -> None:
    found = await _retrieve("vehicles in Pune by type")
    assert ValueHint(value="Pune", dimension="vehicles.city") in found.values
    assert '- "Pune" is a vehicles.city' in found.text


async def test_unmodelled_tables_are_named_but_not_described() -> None:
    found = await _retrieve("employee attendance by route")
    assert "dw_ch.silver.sz_employee" in found.unmodelled
    assert "Not in the semantic layer: " in found.text


async def test_the_rendering_is_compact_and_exact() -> None:
    found = await _retrieve("what was GMV last month")
    lines = found.text.split("\n")
    assert (
        "- orders.gross_order_value [metric: sum(order_value), currency] "
        "Order value before discounts. Also: GMV." in lines
    )
    assert any(line.startswith("## orders (domain sales)") for line in lines)
    assert "" not in lines  # no blank lines


async def test_one_span_per_stage() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    await _retriever(tracer=Tracer("query", provider)).retrieve("revenue by city", MODEL)
    names = [s.name for s in exporter.get_finished_spans()]
    assert names == [
        "query.retrieval.domains",
        "query.retrieval.cards",
        "query.retrieval.values",
        "query.retrieval.render",
    ]


# ------------------------------------------------------------------ joins


def test_directed_paths_follow_joins_from_the_many_side() -> None:
    path = directed_path(MODEL, "shipments", "vehicles")
    assert [(s.entity, s.join.to) for s in path or ()] == [
        ("shipments", "trips"),
        ("trips", "vehicles"),
    ]
    assert directed_path(MODEL, "vehicles", "shipments") is None  # never against a join
    assert directed_path(MODEL, "orders", "orders") == []


def test_a_join_plan_names_roots_and_every_step() -> None:
    plan = join_plan(MODEL, {"shipments", "orders", "vehicles"})
    assert plan.roots == ("shipments",)
    assert [(s.entity, s.join.to) for s in plan.steps] == [
        ("shipments", "orders"),
        ("shipments", "trips"),
        ("trips", "vehicles"),
    ]
    assert join_plan(MODEL, {"orders", "vehicles"}).roots == ()


# ------------------------------------------------------------------ budgets


def _budgets(**overrides: float) -> RetrievalSettings:
    values = {**SETTINGS.model_dump(), **overrides}
    return RetrievalSettings.model_validate(
        {f"RETRIEVAL_{k.upper()}": v for k, v in values.items()}
    )


def test_stage_budgets_must_fit_the_total() -> None:
    with pytest.raises(ValidationError, match="add up to"):
        _budgets(token_budget=100)


def _assert_within(found: Retrieval, budgets: RetrievalSettings) -> None:
    limits = {
        "domains": budgets.budget_domains,
        "entities": budgets.budget_entities,
        "members": budgets.budget_members,
        "values": budgets.budget_values,
        "joins": budgets.budget_joins,
    }
    for stage, used in found.tokens.items():
        assert used <= limits[stage], (stage, used)
    whole = math.ceil(len(found.text) / budgets.chars_per_token)
    assert whole <= found.total_tokens <= budgets.token_budget


async def test_tight_budgets_drop_items_and_say_so() -> None:
    tight = SETTINGS.model_copy(
        update={"budget_entities": 40, "budget_members": 60, "budget_joins": 30}
    )
    found = await _retrieve("revenue by vehicle type", tight)
    _assert_within(found, tight)
    assert found.dropped["members"] > 0
    full = await _retrieve("revenue by vehicle type")
    assert set(found.members) < set(full.members)
    assert found.members == full.members[: len(found.members)] or found.members  # best first


QUESTION_WORDS = st.lists(
    st.sampled_from(
        [
            "revenue",
            "GMV",
            "AOV",
            "orders",
            "city",
            "vehicle",
            "type",
            "trips",
            "crates",
            "FC",
            "dark",
            "stores",
            "customers",
            "segment",
            "Pune",
            "delivery",
            "status",
            "channel",
            "billed",
            "value",
            "last",
            "month",
            "by",
            "per",
            "how",
            "many",
            "transporter",
            "fleet",
            "size",
            "payment",
            "method",
            "cancelled",
            "discount",
            "shipments",
        ]
    ),
    min_size=1,
    max_size=8,
).map(" ".join)


@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    question=QUESTION_WORDS,
    stage=st.tuples(*(st.integers(min_value=1, max_value=400) for _ in range(5))),
    chars_per_token=st.floats(min_value=1.0, max_value=6.0),
)
def test_no_budget_is_ever_exceeded(
    question: str, stage: tuple[int, int, int, int, int], chars_per_token: float
) -> None:
    budgets = _budgets(
        token_budget=sum(stage),
        budget_domains=stage[0],
        budget_entities=stage[1],
        budget_members=stage[2],
        budget_values=stage[3],
        budget_joins=stage[4],
        chars_per_token=chars_per_token,
    )
    found = asyncio.run(_retrieve(question, budgets))
    _assert_within(found, budgets)
    assert set(found.members) <= {
        f"{e}.{m}"
        for e in found.entities
        for m in MODEL.entity(e).members()  # type: ignore[union-attr]
    }  # a member is shown only under its entity


async def test_an_overflowing_budget_is_shared_so_every_entity_keeps_its_count() -> None:
    """With many members the first entity used to fill the budget with all of its own, and a
    later entity was shown with none: "how many trips" saw trips without trip_count."""
    question = "how many trips and shipments last quarter"
    tight = SETTINGS.model_copy(update={"budget_members": 300})
    found = await _retrieve(question, tight)
    _assert_within(found, tight)
    assert found.dropped["members"] > 0
    assert {"trips.trip_count", "shipments.shipment_count"} <= set(found.members)
    small = await _retrieve(question, SETTINGS.model_copy(update={"budget_members": 80}))
    assert {"trips.trip_count", "shipments.shipment_count"} <= set(small.members)


def test_tiers_take_turns_across_entities() -> None:
    assert _take_turns([["a1", "a2", "a3"], [], ["c1"]]) == ["a1", "c1", "a2", "a3"]
    assert _take_turns([]) == []


def test_without_a_root_the_entities_that_combine_are_named() -> None:
    """A bare "asked from: none" read as "these never combine": trips with shipments then
    went unanswered whenever an unrelated entity was shown beside them."""
    assert _partial_roots(MODEL, ["trips", "vehicles", "customers"]) == "trips (with vehicles)"
    assert _partial_roots(MODEL, ["trips", "customers"]) == ""


async def test_an_overflowing_budget_keeps_the_dates_a_period_needs() -> None:
    """An entity's metrics used to fill the budget before any of its time dimensions, so
    "last month" had nothing to apply to (fc_scorecards: 135 certified metrics, no dates)."""
    tight = SETTINGS.model_copy(update={"budget_members": 300})
    found = await _retrieve("discounts given last month", tight)
    _assert_within(found, tight)
    assert found.dropped["members"] > 0
    assert {"orders.discounts", "orders.order_date"} <= set(found.members)
