"""P3.8 composer and output guard. Unfaithful narratives are rejected (fabricated, mis-rounded,
computed or misplaced numbers, unseen dates); faithful ones pass; the model gets a repair
turn naming what it got wrong; after that, or when the call fails, the answer is written from
the facts by the template, which itself always passes the guard. The fixed sections (how it
was calculated, caveats) are complete whatever the model writes."""

import asyncio
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from harness.core import FakeLlmClient, LlmRequest, SourceUnavailableError
from harness.observability import Tracer
from harness.query import Answer, Composer, FactSheet, build_fact_sheet, member_label, unsupported
from harness.query.compose import PURPOSE
from harness.skills import load_skill
from testkit.composition import (
    BY_CITY,
    BY_CITY_QUESTION,
    BY_CITY_ROWS,
    MONTHLY,
    MONTHLY_QUESTION,
    MONTHLY_ROWS,
    execution,
)
from testkit.semantic import load_starter
from testkit.snapshots import assert_snapshot

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(load_starter())  # nothing certified: caveats name the uncertified metrics
SKILL = load_skill(REPO / "skills", "answer-composition", {"answer-composition": "1.0.0"})
SNAPSHOT = Path(__file__).parent / "snapshots" / "fact_sheets"


def _sheet(
    ir: dict[str, Any] = BY_CITY,
    rows: Any = BY_CITY_ROWS,
    question: str = BY_CITY_QUESTION,
    **kw: Any,
) -> FactSheet:
    plan, done = execution(ir, rows, MODEL, **kw)
    return build_fact_sheet(
        question,
        plan,
        MODEL,
        done,
        preview_rows=20,
        grouping="indian",
        currency="₹",
        rows_scanned=48211,
    )


BY_CITY_SHEET = _sheet()
MONTHLY_SHEET = _sheet(MONTHLY, MONTHLY_ROWS, MONTHLY_QUESTION)


# ------------------------------------------------------------------ the fact sheet


def test_fact_sheet_snapshots(request: pytest.FixtureRequest) -> None:
    """What the model reads, and the fixed sections, for review whenever they change."""
    files = {}
    for name, sheet in (("by_city", BY_CITY_SHEET), ("monthly", MONTHLY_SHEET)):
        files[f"{name}.txt"] = (
            sheet.text
            + "\n\n=== How this was calculated\n"
            + sheet.calculation.body
            + "\n\n=== Caveats\n"
            + "\n".join(sheet.caveats)
            + "\n"
        )
    assert_snapshot(request, SNAPSHOT, files)


def test_the_fact_sheet_states_every_aspect() -> None:
    text = BY_CITY_SHEET.text
    for needle in (
        "Question: What was revenue by city",
        "Revenue (orders.revenue): sum of `total_amount` in orders",
        "Avg order value (orders.avg_order_value): average of `total_amount`",
        "Grouped by: Customer city",
        "Period: Order date from 1 Sep 2026 to 30 Nov 2026 (the previous 3 months)",
        "Filters: Is cancelled: no; Payment method is one of UPI, Card",
        "Total: ₹22,15,068.39 across 4 rows",
        "Pune ₹12,34,567.89 (55.7% of the total)",
        "Lowest: (no value) ₹15,000.00 (0.7% of the total)",
        "Range: ₹15,000.00 to ₹12,34,567.89; mean ₹5,53,767.10 per row",
        "1 row has no value for Customer city",
        "Customer city | Revenue | Avg order value",
    ):
        assert needle in text, needle
    assert "Total:" not in text.split("Avg order value\n")[1]  # averages are never totalled


def test_trend_facts_mark_the_current_period() -> None:
    text = MONTHLY_SHEET.text
    assert (
        "Period: Order date from 1 Oct 2026 to 2 Dec 2026 (the current quarter so far), by month"
        in text
    )
    assert "Change: Oct 2026 412 to Dec 2026 (still in progress) 37: down 375 (-91.0%)" in text
    assert any("still in progress" in c for c in MONTHLY_SHEET.caveats)


def test_labels() -> None:
    assert member_label("orders.gross_order_value", metric=True) == "Gross order value"
    assert member_label("orders.revenue", metric=True) == "Revenue"
    assert member_label("customers.city") == "Customer city"
    assert member_label("fulfilment_centres.city") == "Fulfilment centre city"
    assert member_label("vehicles.vehicle_type") == "Vehicle type"
    assert member_label("orders.payment_method") == "Payment method"


# ------------------------------------------------------------------ the output guard

FAITHFUL = [
    "Revenue over the previous 3 months was ₹22,15,068.39, and Pune led with ₹12,34,567.89.",
    "Pune brought in about ₹12.3 lakh, roughly 56% of the total.",
    "Mumbai followed with ₹8,45,000.00 (38.1%), and Nagpur trailed at ₹1.2 lakh (5.4%).",
    "Revenue ranged from ₹15,000.00 to ₹12,34,567.89, with a mean of ₹5,53,767.10 per row.",
    "Mumbai's average order value of ₹1,730.25 was the highest; Nagpur's ₹980.00 the lowest.",
    "1 row has no customer city.",
    "This covers 1 Sep 2026 to 30 Nov 2026.",
]


def test_a_faithful_narrative_passes() -> None:
    assert unsupported(FAITHFUL, BY_CITY_SHEET) == []


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("Pune grew 20% on the previous quarter.", ["20%"]),  # invented
        ("Pune made ₹12.4 lakh.", ["₹12.4 lakh"]),  # rounded wrongly
        ("Pune and Mumbai together made ₹20,79,567.89.", ["₹20,79,567.89"]),  # a computed sum
        ("Pune and Mumbai make up 93.8% of revenue.", ["93.8%"]),  # computed
        ("Pune made 1.46 times Mumbai's revenue.", ["1.46"]),  # a ratio
        ("Pune brought in ₹12.3 crore.", ["₹12.3 crore"]),  # the wrong scale
        ("Pune's share was 56.", ["56"]),  # a percentage without its sign
        ("There were 4% fewer cities.", ["4%"]),  # a count passed off as a percentage
        ("Orders peaked on 2026-10-15.", ["2026-10-15"]),  # a date it never saw
        # a known limit: a real figure (Pune's) attached to the wrong group passes, since the
        # guard proves every number is a fact, not which group it belongs to
        ("Nagpur's average order was ₹1,520.50.", []),
    ],
)
def test_an_unfaithful_narrative_is_rejected(text: str, refused: list[str]) -> None:
    assert unsupported([*FAITHFUL, text], BY_CITY_SHEET) == refused


def test_the_skill_example_passes_the_guard() -> None:
    """The skill's worked example is written for the by-city case: it must model the rule."""
    example = json.loads(re.search(r"```json\n(.*?)\n```", SKILL.instructions, re.S).group(1))  # type: ignore[union-attr]
    texts = [
        example["headline"],
        *example["key_findings"],
        example["breakdown"],
        example["trend"],
        *example["follow_ups"],
    ]
    assert unsupported(texts, BY_CITY_SHEET) == []


# ------------------------------------------------------------------ the composer


def _draft(**overrides: Any) -> str:
    draft = {
        "headline": (
            "Revenue over the previous 3 months was ₹22,15,068.39, "
            "and Pune led with ₹12,34,567.89 (55.7%)."
        ),
        "key_findings": FAITHFUL[1:5],
        "breakdown": "Pune and Mumbai lead by far; Nagpur trails at 5.4%.",
        "trend": "",
        "follow_ups": [
            "How did revenue by city change month by month?",
            "Which payment method leads in Pune?",
            "Why did Nagpur trail?",
            "One too many?",
        ],
    }
    return json.dumps({**draft, **overrides})


def _scripted(*answers: str | Exception) -> Callable[[LlmRequest], str]:
    replies: Iterator[str | Exception] = iter(answers)

    def reply(_: LlmRequest) -> str:
        answer = next(replies)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return reply


def _composer(
    *answers: str | Exception, tracer: Tracer | None = None
) -> tuple[Composer, FakeLlmClient]:
    llm = FakeLlmClient({PURPOSE: _scripted(*answers)}, model="small-model")
    composer = Composer(
        llm,
        SKILL,
        max_tokens=4000,
        repair_max=1,
        preview_rows=20,
        grouping="indian",
        currency="₹",
        tracer=tracer,
    )
    return composer, llm


async def _compose(
    composer: Composer, ir: dict[str, Any] = BY_CITY, rows: Any = BY_CITY_ROWS
) -> Answer:
    plan, done = execution(ir, rows, MODEL)
    return await composer.compose(BY_CITY_QUESTION, plan, MODEL, done, rows_scanned=48211)


def _titles(answer: Answer) -> list[str]:
    return [s.title for s in answer.sections]


async def test_a_faithful_answer_is_taken_with_every_section() -> None:
    composer, llm = _composer(_draft())
    answer = await _compose(composer)
    assert (answer.fallback, answer.attempts, answer.rejected, answer.model) == (
        False,
        1,
        (),
        "small-model",
    )
    assert answer.headline.startswith("Revenue over the previous 3 months was ₹22,15,068.39")
    assert _titles(answer) == ["Key findings", "Breakdown", "How this was calculated", "Caveats"]
    assert answer.sections[0].body.count("\n- ") == 3  # four findings as a list
    assert len(answer.follow_ups) == 3  # capped
    assert answer.skill == "answer-composition@1.0.0"
    assert answer.chart.type.value == "bar"
    (request,) = llm.calls
    assert request.system == SKILL.instructions
    assert request.messages[0].content == BY_CITY_SHEET.text


async def test_fixed_sections_hold_the_calculation_and_every_caveat() -> None:
    composer, _ = _composer(_draft())
    answer = await _compose(composer)
    calculation = answer.sections[-2].body
    for needle in (
        "**Revenue** (`orders.revenue`): sum of `total_amount` in orders",
        "**Grouped by:** Customer city",
        "dates in Asia/Kolkata",
        "**Filters:** Is cancelled: no; Payment method is one of UPI, Card",
        "**Sorted by:** Revenue (highest first)",
        "about 48,211 rows read, from source `dw_ch`",
    ):
        assert needle in calculation, needle
    caveats = answer.sections[-1].body
    assert "1 row has no value for Customer city" in caveats
    assert "Revenue is not certified yet" in caveats
    assert "Avg order value is not certified yet" in caveats


async def test_unsupported_numbers_go_back_to_the_model_once() -> None:
    wrong = _draft(breakdown="Pune and Mumbai make up 93.8% of revenue, growing 20%.")
    composer, llm = _composer(wrong, _draft())
    answer = await _compose(composer)
    assert (answer.fallback, answer.attempts, answer.rejected) == (False, 2, ("93.8%", "20%"))
    repair = llm.calls[1].messages
    assert [m.role for m in repair] == ["user", "assistant", "user"]
    assert '"93.8%", "20%"' in repair[2].content
    assert "do not calculate new ones" in repair[2].content


async def test_an_answer_that_stays_unfaithful_falls_back_to_the_facts() -> None:
    wrong = _draft(headline="Revenue grew 20%.")
    composer, _ = _composer(wrong, wrong)
    answer = await _compose(composer)
    assert (answer.fallback, answer.attempts, answer.rejected) == (True, 2, ("20%",))
    assert answer.headline == "Pune has the highest revenue: ₹12,34,567.89, 55.7% of the total."
    assert _titles(answer) == ["Key findings", "How this was calculated", "Caveats"]
    assert "Revenue: Total: ₹22,15,068.39 across 4 rows" in answer.sections[0].body
    assert answer.follow_ups == ()


@pytest.mark.parametrize(
    "failure",
    ["not json", json.dumps({"headline": "x"}), "word " * 5000, SourceUnavailableError("down")],
)
async def test_a_failed_call_falls_back_to_the_facts(failure: str | Exception) -> None:
    composer, _ = _composer(failure)
    answer = await _compose(composer)
    assert (answer.fallback, answer.attempts) == (True, 1)
    assert answer.headline.startswith("Pune has the highest revenue")


async def test_an_empty_result_needs_no_model() -> None:
    composer, llm = _composer()
    answer = await _compose(composer, rows=[])
    assert (answer.fallback, answer.attempts, answer.headline) == (
        True,
        0,
        "No data matched this question.",
    )
    assert "No rows matched: check the period and the filters." in answer.caveats
    assert llm.calls == []


@pytest.mark.parametrize(
    ("ir", "rows", "truncated"),
    [
        (BY_CITY, BY_CITY_ROWS, False),
        (BY_CITY, BY_CITY_ROWS, True),
        (MONTHLY, MONTHLY_ROWS, False),
        ({"metrics": ["orders.revenue"]}, [(4200.5,)], False),
        (
            {"metrics": ["orders.avg_order_value"], "dimensions": ["customers.segment"]},
            [("Gold", 1200.0), ("Silver", None)],
            False,
        ),
        (
            {
                **MONTHLY,
                "metrics": ["orders.order_count", "orders.revenue"],
                "dimensions": ["customers.city"],
            },
            [
                ("Pune", "2026-10-01", 4, 400.0),
                ("Pune", "2026-11-01", 6, 650.5),
                (None, "2026-11-01", 1, 99.9),
            ],
            False,
        ),
    ],
)
def test_the_template_answer_always_passes_the_guard(
    ir: dict[str, Any], rows: Any, truncated: bool
) -> None:
    sheet = _sheet(ir, rows, truncated=truncated)
    assert unsupported([sheet.fallback_headline, *sheet.fallback_findings], sheet) == []
    if truncated:
        assert any("cut at the row limit" in c for c in sheet.caveats)


async def test_one_span_with_the_outcome() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    composer, _ = _composer(_draft(trend="Up 99%."), _draft(), tracer=Tracer("query", provider))
    await _compose(composer)
    (span,) = exporter.get_finished_spans()
    assert span.name == "query.compose"
    assert span.attributes is not None
    assert (
        span.attributes["t2s.answer.fallback"],
        span.attributes["t2s.answer.attempts"],
        span.attributes["t2s.answer.rejected"],
    ) == (False, 2, 1)


def test_a_bridged_query_says_what_it_was_joined_through() -> None:
    """Revenue by vehicle type is asked from shipments: an order counts under each vehicle
    type it was carried by, so the rows don't add up and no total is given."""
    sheet = _sheet(
        {"metrics": ["orders.revenue"], "dimensions": ["vehicles.vehicle_type"]},
        [
            {"vehicles.vehicle_type": "truck", "orders.revenue": 1000.0},
            {"vehicles.vehicle_type": "van", "orders.revenue": 500.0},
        ],
        "Revenue by vehicle type",
    )
    for text in (sheet.text, sheet.calculation.body):
        assert "Joined through: orders are linked to Vehicle type through shipments" in (
            text.replace("**", "")
        )
    assert "Total:" not in sheet.text
    assert "Joined through" not in BY_CITY_SHEET.text  # an order has one customer city


def test_a_breakdown_by_a_many_side_member_is_not_totalled() -> None:
    sheet = _sheet(
        {"metrics": ["orders.order_count"], "dimensions": ["shipments.app_status"]},
        [
            {"shipments.app_status": "DELIVERED", "orders.order_count": 4},
            {"shipments.app_status": "RETURNED", "orders.order_count": 2},
        ],
        "Orders by shipment status",
    )
    assert "orders are linked to App status through shipments" in sheet.text
    assert "Total:" not in sheet.text
