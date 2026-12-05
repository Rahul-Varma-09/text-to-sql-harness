"""Narration (P7.8) with scripted model answers: the fact sheet, numbers checked, one repair,
the template when the model fails or keeps inventing numbers."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from harness.core import (
    FakeClock,
    FakeLlmClient,
    FindingKind,
    InMemoryCacheStore,
    LlmRequest,
    LlmTier,
    LlmUnavailableError,
    MeasureKind,
    SemanticModel,
    VerdictDecision,
)
from harness.insights import NARRATION_SKILL, Narrator
from harness.insights.narration import PURPOSE
from harness.semantic import YamlSemanticStore
from harness.skills import load_skill, parse_pins
from testkit.narration import BILLING, NOW, PEER

REPO = Path(__file__).resolve().parents[3]
SKILL = load_skill(REPO / "skills", NARRATION_SKILL, parse_pins(["insight-narration@1.1.0"]))

GOOD = {
    "headline": (
        "Hyderabad earns ₹9,623.10 per order, far below the ₹28,243.62 the best cities earn."
    ),
    "what_happened": (
        "Over 6 Sep 2026 to 4 Dec 2026, Hyderabad's orders brought in ₹9,623.10 each, while the "
        "top quarter of cities earned ₹28,243.62. The figure rests on only 6 orders, and it was "
        "re-checked against the warehouse."
    ),
    "why_it_matters": "Matching its peers is worth an estimated ₹1.1 lakh in revenue.",
    "next_step": (
        "Confirm the six orders are complete before acting, then compare pricing with Pune."
    ),
}


def answer(*texts: dict[str, Any] | str) -> Callable[[LlmRequest], str]:
    """The model's answers, one per call."""
    queue = [t if isinstance(t, str) else json.dumps(t) for t in texts]

    def respond(_: LlmRequest) -> str:
        return queue.pop(0)

    return respond


def narrator(
    *texts: dict[str, Any] | str, grouping: str = "indian"
) -> tuple[Narrator, FakeLlmClient]:
    llm = FakeLlmClient({PURPOSE: answer(*texts)})
    return (
        Narrator(llm, SKILL, max_tokens=800, repair_max=1, grouping=grouping, currency="₹"),  # type: ignore[arg-type]
        llm,
    )


@pytest.fixture
async def model() -> SemanticModel:
    return await YamlSemanticStore(REPO / "semantic" / "model").load()


# ------------------------------------------------------------------ the fact sheet


def test_the_fact_sheet(model: SemanticModel) -> None:
    sheet = narrator()[0].fact_sheet(PEER, model)
    lines = sheet.text.splitlines()
    assert lines[0] == "Finding: a growth opportunity (growth), domain sales"
    assert "Segment: city Hyderabad" in lines
    assert "Period: 6 Sep 2026 to 4 Dec 2026" in lines
    assert "This segment's rate: ₹9,623.10" in lines  # revenue per order is money
    assert "The peers' benchmark rate: ₹28,243.62" in lines
    assert "Difference between the two: ₹18,620.52" in lines
    assert "Difference as a share of the second: 65.9%" in lines
    assert "Records behind it: 6" in lines
    assert lines[lines.index("Records behind it: 6") + 1].startswith(
        "Estimated impact: ₹1,11,723.12"
    )
    assert "Detector's confidence: 84.0%" in lines
    assert "Evidence re-checked: verified on 5 Dec 2026" in lines
    assert any(line.startswith("Laya's verdict: hold (Money is at stake") for line in lines)
    assert lines[-1] == "Found 1 time(s), first on 5 Dec 2026"


def test_a_share_is_written_as_a_percentage(model: SemanticModel) -> None:
    evidence = PEER.evidence[0]
    assert evidence.measure is not None
    share = PEER.model_copy(
        update={
            "evidence": (
                evidence.model_copy(
                    update={
                        "measure": evidence.measure.model_copy(
                            update={
                                "kind": MeasureKind.SHARE_TREND,
                                "per": None,
                                "dimension": "orders.payment_method",
                                "items": ("UPI",),
                            }
                        ),
                        "observed": 0.52,
                        "expected": 0.4,
                    }
                ),
            )
        }
    )
    text = narrator()[0].fact_sheet(share, model).text
    assert "The share at the end of the window: 52.0%" in text
    assert "The share at its start: 40.0%" in text


def test_a_rules_limit_is_named_as_a_limit(model: SemanticModel) -> None:
    lines = narrator()[0].fact_sheet(BILLING, model).text.splitlines()
    assert "Observed value the rule checks: ₹10,497.96" in lines
    assert "The rule's limit (not the value it limits): ₹13,215.40" in lines
    anomaly = BILLING.model_copy(update={"kind": FindingKind.ANOMALY})
    text = narrator()[0].fact_sheet(anomaly, model).text
    assert "Expected from the history's trend and season: ₹13,215.40" in text


# ------------------------------------------------------------------ numbers checked


async def test_a_narration_with_the_sheets_numbers_is_kept(model: SemanticModel) -> None:
    n, llm = narrator(GOOD)
    out = await n.narrate(PEER, model)
    assert (out.fallback, out.attempts, out.rejected) == (False, 1, ())
    assert out.headline == GOOD["headline"]
    assert out.why_it_matters.endswith("₹1.1 lakh in revenue.")  # rounding is fine
    assert (out.model, out.skill, out.finding_id) == ("fake-llm", SKILL.ref, PEER.id)
    (request,) = llm.calls
    assert (request.purpose, request.tier, request.system) == (
        PURPOSE,
        LlmTier.SMALL,
        SKILL.instructions,
    )
    assert request.response_schema is not None
    assert request.messages[0].content == n.fact_sheet(PEER, model).text


@pytest.mark.parametrize(
    ("bad", "refused"),
    [
        ("Hyderabad could earn ₹18,700 more per order.", "₹18,700"),  # not a fact
        ("That is 3x lower than the best cities.", "3"),  # a ratio of its own
        ("Revenue fell 66.5% short of the benchmark.", "66.5%"),  # 65.9% is the fact
        ("It was seen on 2026-12-01.", "2026-12-01"),  # an ISO date not on the sheet
    ],
)
async def test_a_made_up_number_is_sent_back_once(
    model: SemanticModel, bad: str, refused: str
) -> None:
    n, llm = narrator(GOOD | {"what_happened": bad}, GOOD)
    out = await n.narrate(PEER, model)
    assert (out.fallback, out.attempts) == (False, 2)
    assert refused in out.rejected
    repair = llm.calls[1].messages[-1].content
    assert repair.startswith("These numbers are not in the fact sheet:")
    assert f'"{refused}"' in repair


async def test_numbers_still_wrong_after_the_repair_fall_back(model: SemanticModel) -> None:
    bad = GOOD | {"headline": "Hyderabad is ₹99 short."}
    n, llm = narrator(bad, bad)
    out = await n.narrate(PEER, model)
    assert (out.fallback, out.attempts, out.rejected) == (True, 2, ("₹99",))
    assert len(llm.calls) == 2
    assert out.headline == PEER.title
    assert out.what_happened == PEER.summary


@pytest.mark.parametrize("reply", ["not json", json.dumps({"headline": "only this"})])
async def test_a_bad_answer_falls_back(model: SemanticModel, reply: str) -> None:
    out = await narrator(reply)[0].narrate(PEER, model)
    assert (out.fallback, out.attempts) == (True, 1)


async def test_a_model_outage_falls_back(model: SemanticModel) -> None:
    def down(_: LlmRequest) -> str:
        raise LlmUnavailableError("the model is down")

    llm = FakeLlmClient({PURPOSE: down})
    n = Narrator(llm, SKILL, max_tokens=800, repair_max=1, grouping="indian", currency="₹")
    out = await n.narrate(BILLING, model)
    assert (out.fallback, out.model) == (True, None)


async def test_a_narration_is_reused_until_the_finding_changes(model: SemanticModel) -> None:
    llm = FakeLlmClient({PURPOSE: answer(GOOD, GOOD)})
    cache = InMemoryCacheStore(FakeClock(NOW))
    n = Narrator(
        llm,
        SKILL,
        max_tokens=800,
        repair_max=1,
        grouping="indian",
        currency="₹",
        cache=cache,
        cache_ttl_s=60,
    )
    first = await n.narrate(PEER, model)
    again = await n.narrate(PEER, model)
    assert len(llm.calls) == 1  # the second came from the cache
    assert (again.headline, again.attempts, again.finding_id) == (first.headline, 0, PEER.id)
    changed = PEER.model_copy(update={"times_seen": 2})  # found again: a new fact sheet
    await n.narrate(changed, model)
    assert len(llm.calls) == 2


async def test_a_template_narration_is_not_kept(model: SemanticModel) -> None:
    llm = FakeLlmClient({PURPOSE: answer("not json", GOOD)})
    n = Narrator(
        llm,
        SKILL,
        max_tokens=800,
        repair_max=1,
        grouping="indian",
        currency="₹",
        cache=InMemoryCacheStore(FakeClock(NOW)),
        cache_ttl_s=60,
    )
    assert (await n.narrate(PEER, model)).fallback
    assert not (await n.narrate(PEER, model)).fallback  # tried the model again


# ------------------------------------------------------------------ the template


def test_the_template_follows_the_verdict() -> None:
    n = narrator()[0]
    sheet = n.fact_sheet(PEER)
    held = n.fallback(PEER, sheet, 1, [], None)
    assert held.why_it_matters.startswith("Estimated impact: ₹1,11,723.12. Revenue if")
    assert held.next_step.startswith("Confirm it before acting: Money is at stake")
    rejected = PEER.model_copy(
        update={"verdict": PEER.verdict.model_copy(update={"decision": VerdictDecision.REJECT})}  # type: ignore[union-attr]
    )
    assert n.fallback(rejected, sheet, 1, [], None).next_step.startswith(
        "The evidence didn't hold up"
    )
    growth = PEER.model_copy(update={"impact": None, "verdict": None})
    plain = n.fallback(growth, sheet, 1, [], None)
    assert plain.why_it_matters == "A growth opportunity, with no money estimate."
    assert plain.next_step == "Review the finding and decide whether to act on it."
    mistake = BILLING.model_copy(update={"impact": None})
    assert n.fallback(mistake, sheet, 1, [], None).why_it_matters.startswith("No money estimate")


def test_international_grouping(model: SemanticModel) -> None:
    text = narrator(grouping="international")[0].fact_sheet(PEER, model).text
    assert "Estimated impact: ₹111,723.12" in text
