"""P3.9 follow-up deltas on a scripted model: what it sends, a delta merged and validated, repair
turns for a delta that can't be applied, an unknown member or a breakdown that can't be
joined, a follow-up that is really a new question, and failures."""

import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from harness.config import load_settings
from harness.core import FakeLlmClient, LlmRequest, QueryIR
from harness.query import DeltaGenerator, FollowUp, FollowUpStatus
from harness.query.followup import PURPOSE, RESPONSE_SCHEMA
from harness.skills import load_skill
from testkit.followups import BASE, BASE_QUESTION, TODAY, follow_up_retrieval

REPO = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO / ".env.test")
SKILL = load_skill(REPO / "skills", "query-ir-delta", {"query-ir-delta": "1.2.0"})
MODEL, RETRIEVAL = asyncio.run(follow_up_retrieval("now by vehicle type", SETTINGS.retrieval))

EMPTY: dict[str, Any] = {
    "replace_metrics": None, "add_metrics": [], "remove_metrics": [],
    "replace_dimensions": None, "add_dimensions": [], "remove_dimensions": [],
    "set_filters": [], "remove_filters": [], "time": None, "period": None,
    "granularity": None, "clear_granularity": False, "clear_time": False,
    "order_by": None, "limit": None, "clear_limit": False,
}  # fmt: skip


def _ok(**delta: Any) -> str:
    return json.dumps({"status": "ok", "reason": "The change.", "delta": {**EMPTY, **delta}})


def _scripted(*answers: str) -> Callable[[LlmRequest], str]:
    replies: Iterator[str] = iter(answers)
    return lambda _: next(replies)


def _generator(*answers: str, repair_max: int = 2) -> tuple[DeltaGenerator, FakeLlmClient]:
    llm = FakeLlmClient({PURPOSE: _scripted(*answers)}, model="small-model")
    return DeltaGenerator(llm, SKILL, max_tokens=1200, repair_max=repair_max, max_rows=10_000), llm


async def _run(
    generator: DeltaGenerator, base: QueryIR = BASE, follow_up: str = "now by vehicle type"
) -> FollowUp:
    return await generator.generate(follow_up, BASE_QUESTION, base, RETRIEVAL, MODEL, today=TODAY)


async def test_a_delta_is_merged_onto_the_previous_query() -> None:
    generator, llm = _generator(_ok(replace_dimensions=["vehicles.vehicle_type"]))
    result = await _run(generator)
    assert (result.status, result.attempts, result.model) == (FollowUpStatus.OK, 1, "small-model")
    assert result.ir is not None
    assert result.ir.dimensions == ("vehicles.vehicle_type",)
    assert result.ir.filters == BASE.filters
    assert result.ir.time == BASE.time
    assert result.changes == ("dimensions: vehicles.vehicle_type (was shipments.channel)",)
    (request,) = llm.calls
    assert request.system == SKILL.instructions
    assert request.response_schema == RESPONSE_SCHEMA
    prompt = request.messages[0].content
    assert f"Previous question: {BASE_QUESTION}" in prompt
    assert '"dimensions": ["shipments.channel"]' in prompt
    assert "Follow-up: now by vehicle type" in prompt
    assert "vehicles.vehicle_type [dimension: string]" in prompt  # retrieval for the follow-up


async def test_a_delta_that_cannot_be_applied_goes_back_to_the_model() -> None:
    generator, llm = _generator(
        _ok(add_dimensions=["orders.order_date"]),  # the time dimension again
        _ok(granularity="week"),
    )
    result = await _run(generator, follow_up="by week")
    assert (result.status, result.attempts) == (FollowUpStatus.OK, 2)
    repair = llm.calls[1].messages[2].content
    assert repair.startswith("The change can't be applied:")
    assert "time dimension" in repair


async def test_an_unknown_member_is_repaired_with_a_suggestion() -> None:
    generator, llm = _generator(
        _ok(replace_dimensions=["vehicles.vehicle_kind"]),
        _ok(replace_dimensions=["vehicles.vehicle_type"]),
    )
    result = await _run(generator)
    assert (result.status, result.attempts) == (FollowUpStatus.OK, 2)
    repair = llm.calls[1].messages[2].content
    assert repair.startswith("The merged query has problems.")
    assert "dimensions[0]" in repair
    assert "vehicles.vehicle_type" in repair


async def test_a_breakdown_that_cannot_be_joined_is_repaired() -> None:
    lines = QueryIR(metrics=("items.line_count",))
    generator, llm = _generator(
        _ok(add_dimensions=["vehicles.vehicle_type"]),  # nothing reaches items and vehicles
        _ok(replace_metrics=["shipments.shipment_count"], add_dimensions=["vehicles.vehicle_type"]),
    )
    result = await _run(generator, base=lines, follow_up="order lines by vehicle type")
    assert (result.status, result.attempts) == (FollowUpStatus.OK, 2)
    assert "cannot be joined" in llm.calls[1].messages[2].content


@pytest.mark.parametrize("status", ["new_question", "cannot_answer"])
async def test_not_a_change(status: str) -> None:
    answer = json.dumps({"status": status, "reason": " A different subject. ", "delta": None})
    generator, _ = _generator(answer)
    result = await _run(generator, follow_up="what about employee attendance?")
    assert (result.status, result.ir, result.reason) == (
        FollowUpStatus(status),
        None,
        "A different subject.",
    )


async def test_it_gives_up_after_the_repair_turns() -> None:
    wrong = _ok(replace_dimensions=["vehicles.nope"])
    generator, llm = _generator(wrong, wrong, repair_max=1)
    result = await _run(generator)
    assert (result.status, result.attempts, result.ir) == (FollowUpStatus.INVALID, 2, None)
    assert [i.code.value for i in result.issues] == ["unknown_member"]
    assert len(llm.calls) == 2


@pytest.mark.parametrize(
    "answer",
    [
        "not json",
        json.dumps({"status": "ok", "reason": "x"}),
        json.dumps({"status": "ok", "reason": "", "delta": {"limit": 5, "clear_limit": True}}),
    ],
)
async def test_a_failed_call_is_reported(answer: str) -> None:
    generator, _ = _generator(answer)
    result = await _run(generator)
    assert (result.status, result.attempts) == (FollowUpStatus.FAILED, 1)


async def test_ok_without_a_delta_is_repaired() -> None:
    generator, llm = _generator(
        json.dumps({"status": "ok", "reason": "x", "delta": None}),
        _ok(replace_dimensions=["vehicles.vehicle_type"]),
    )
    result = await _run(generator)
    assert (result.status, result.attempts) == (FollowUpStatus.OK, 2)
    assert "no delta" in llm.calls[1].messages[2].content
