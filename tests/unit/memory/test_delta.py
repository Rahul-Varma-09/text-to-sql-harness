"""P3.9 IR delta merge: each kind of follow-up as a case, the rules for what carries over,
contradictory deltas, merges that would leave an invalid query, and properties (an empty
delta changes nothing; a merge is valid or refused, never broken; adding then removing a
metric restores the query). The delta skill's own examples must merge as they claim."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from harness.core import QueryIR
from harness.memory import IRDelta, MergeError, merge
from harness.skills import load_skill

REPO = Path(__file__).resolve().parents[3]
BASE = QueryIR.model_validate(
    {
        "metrics": ["shipments.shipment_count"],
        "dimensions": ["shipments.channel"],
        "filters": [{"member": "shipments.customer_city", "op": "equals", "values": ["Mumbai"]}],
        "time": {
            "dimension": "orders.order_date",
            "period": {"kind": "relative", "unit": "month", "count": 1},
        },
        "order_by": [{"member": "shipments.channel", "direction": "asc"}],
    }
)


def _merge(delta: dict[str, Any], base: QueryIR = BASE) -> tuple[dict[str, Any], tuple[str, ...]]:
    result = merge(base, IRDelta.model_validate(delta))
    return result.ir.model_dump(mode="json", exclude_defaults=True), result.changes


@pytest.mark.parametrize(
    ("follow_up", "delta", "expected", "changes"),
    [
        (
            "now by vehicle type",
            {"replace_dimensions": ["vehicles.vehicle_type"]},
            {"dimensions": ["vehicles.vehicle_type"], "order_by": None},
            [
                "dimensions: vehicles.vehicle_type (was shipments.channel)",
                "no longer sorted by shipments.channel",
            ],
        ),
        (
            "also by vehicle type",
            {"add_dimensions": ["vehicles.vehicle_type"]},
            {"dimensions": ["shipments.channel", "vehicles.vehicle_type"]},
            ["added dimension vehicles.vehicle_type"],
        ),
        (
            "same for Pune",
            {
                "set_filters": [
                    {"member": "shipments.customer_city", "op": "equals", "values": ["Pune"]}
                ]
            },
            {
                "filters": [
                    {"member": "shipments.customer_city", "op": "equals", "values": ["Pune"]}
                ]
            },
            [
                "filter shipments.customer_city equals Pune"
                " (was shipments.customer_city equals Mumbai)"
            ],
        ),
        (
            "only app orders",
            {"set_filters": [{"member": "shipments.channel", "op": "equals", "values": ["app"]}]},
            {
                "filters": [
                    {"member": "shipments.customer_city", "op": "equals", "values": ["Mumbai"]},
                    {"member": "shipments.channel", "op": "equals", "values": ["app"]},
                ]
            },
            ["added filter shipments.channel equals app"],
        ),
        (
            "all cities",
            {"remove_filters": ["shipments.customer_city"]},
            {"filters": None},
            ["dropped filter shipments.customer_city equals Mumbai"],
        ),
        (
            "only last week",
            {"period": {"kind": "relative", "unit": "week", "count": 1}},
            {
                "time": {
                    "dimension": "orders.order_date",
                    "period": {"kind": "relative", "unit": "week", "count": 1},
                }
            },
            ["period: last 1 week(s)"],
        ),
        (
            "for March",
            {"period": {"kind": "absolute", "start": "2026-03-01", "end": "2026-03-31"}},
            {
                "time": {
                    "dimension": "orders.order_date",
                    "period": {"kind": "absolute", "start": "2026-03-01", "end": "2026-03-31"},
                }
            },
            ["period: 2026-03-01 to 2026-03-31"],
        ),
        (
            "by month",
            {"granularity": "month"},
            {
                "time": {
                    "dimension": "orders.order_date",
                    "period": {"kind": "relative", "unit": "month", "count": 1},
                    "granularity": "month",
                }
            },
            ["time bucket: month"],
        ),
        ("for all time", {"clear_time": True}, {"time": None}, ["dropped the time window"]),
        (
            "top 5",
            {"order_by": [{"member": "shipments.shipment_count", "direction": "desc"}], "limit": 5},
            {"order_by": [{"member": "shipments.shipment_count"}], "limit": 5},
            ["sorted by shipments.shipment_count desc", "limit 5"],
        ),
        (
            "also billed value",
            {"add_metrics": ["shipments.billed_value"]},
            {"metrics": ["shipments.shipment_count", "shipments.billed_value"]},
            ["added metric shipments.billed_value"],
        ),
        (
            "just billed value",
            {"replace_metrics": ["shipments.billed_value"]},
            {"metrics": ["shipments.billed_value"]},
            ["metrics: shipments.billed_value (was shipments.shipment_count)"],
        ),
    ],
)
def test_follow_ups_merge(
    follow_up: str, delta: dict[str, Any], expected: dict[str, Any], changes: list[str]
) -> None:
    result = merge(BASE, IRDelta.model_validate(delta))
    want = {**BASE.model_dump(mode="json"), **expected}
    assert result.ir == QueryIR.model_validate({k: v for k, v in want.items() if v is not None}), (
        follow_up
    )
    assert list(result.changes) == changes


def test_repeating_what_is_there_changes_nothing() -> None:
    same = {
        "add_dimensions": ["shipments.channel"],
        "set_filters": [
            {"member": "shipments.customer_city", "op": "equals", "values": ["Mumbai"]}
        ],
        "order_by": [{"member": "shipments.channel", "direction": "asc"}],
    }
    merged, changes = _merge(same)
    assert merged == BASE.model_dump(mode="json", exclude_defaults=True)
    assert changes == ()


@pytest.mark.parametrize(
    "delta",
    [
        {"limit": 5, "clear_limit": True},
        {"clear_time": True, "period": {"kind": "relative", "unit": "week", "count": 1}},
        {"granularity": "month", "clear_granularity": True},
        {"replace_metrics": ["a.b"], "add_metrics": ["c.d"]},
        {"replace_dimensions": [], "remove_dimensions": ["shipments.channel"]},
    ],
)
def test_contradictory_deltas_are_refused(delta: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="can't set both"):
        IRDelta.model_validate(delta)


@pytest.mark.parametrize(
    ("delta", "message"),
    [
        ({"replace_metrics": [], "replace_dimensions": []}, "at least one metric or dimension"),
        ({"add_dimensions": ["orders.order_date"]}, "time dimension"),
        ({"add_dimensions": ["shipments.shipment_count"]}, "both metric and dimension"),
    ],
)
def test_a_merge_that_breaks_the_query_says_why(delta: dict[str, Any], message: str) -> None:
    with pytest.raises(MergeError, match=message):
        merge(BASE, IRDelta.model_validate(delta))


def test_period_or_bucket_need_a_time_window() -> None:
    no_time = BASE.model_copy(update={"time": None})
    with pytest.raises(MergeError, match="no time window"):
        merge(
            no_time,
            IRDelta.model_validate({"period": {"kind": "relative", "unit": "week", "count": 1}}),
        )
    with pytest.raises(MergeError, match="no time window"):
        merge(no_time, IRDelta.model_validate({"granularity": "day"}))


# ------------------------------------------------------------------ properties

members = st.sampled_from(
    [
        "shipments.billed_value",
        "shipments.delivery_charges",
        "vehicles.vehicle_type",
        "trips.job_type",
    ]
)


@given(st.builds(lambda: IRDelta()))
def test_an_empty_delta_changes_nothing(delta: IRDelta) -> None:
    result = merge(BASE, delta)
    assert (result.ir, result.changes) == (BASE, ())


@given(
    add=st.lists(members, max_size=3, unique=True),
    remove=st.lists(
        st.sampled_from([*BASE.metrics, *BASE.dimensions, "x.y"]), max_size=2, unique=True
    ),
    limit=st.none() | st.integers(min_value=1, max_value=50),
)
def test_a_merge_is_valid_or_refused(add: list[str], remove: list[str], limit: int | None) -> None:
    delta = IRDelta(
        add_dimensions=tuple(add),
        remove_metrics=tuple(remove),
        remove_dimensions=tuple(remove),
        limit=limit,
    )
    try:
        result = merge(BASE, delta)
    except MergeError:
        return
    QueryIR.model_validate(result.ir.model_dump())  # still a valid query
    assert (
        set((result.ir.order_by and [o.member for o in result.ir.order_by]) or [])
        <= result.ir.selected()
    )


@given(st.lists(members, min_size=1, max_size=3, unique=True))
def test_adding_then_removing_metrics_restores_the_query(added: list[str]) -> None:
    grown = merge(BASE, IRDelta(add_metrics=tuple(added))).ir
    assert merge(grown, IRDelta(remove_metrics=tuple(added))).ir == BASE


def test_the_skill_examples_merge_as_they_say() -> None:
    skill = load_skill(REPO / "skills", "query-ir-delta", {"query-ir-delta": "1.2.0"})
    example_base = QueryIR.model_validate(BASE.model_dump(exclude={"order_by"}))
    answers = [json.loads(b) for b in re.findall(r"```json\n(.*?)\n```", skill.instructions, re.S)]
    merged = [
        merge(example_base, IRDelta.model_validate(a["delta"])).ir for a in answers if a["delta"]
    ]
    assert [ir.dimensions for ir in merged] == [
        ("vehicles.vehicle_type",),
        ("shipments.channel",),
        ("shipments.channel",),
    ]
    assert merged[1].filters[0].values == ("Pune",)
    assert (merged[2].filters, merged[2].limit) == ((), 3)
    assert [a["status"] for a in answers][-1] == "new_question"
