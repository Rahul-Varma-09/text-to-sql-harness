"""The Growth Advisor (P9.5): turns the insights module's growth opportunities into concrete
actions, each one an experiment, with the ``growth-playbooks`` skill as its method.

Its answer is JSON (``GrowthAdvice``): at most a few suggestions, **each with a complete test
design** (hypothesis, primary metric, unit, segment, control, treatment, duration, sample,
success criterion, guardrails). ``check_advice`` is its runtime finish check: an answer that
doesn't parse, or has a suggestion without a full design, is refused and sent back to the
model; a stopped run whose wrap-up still fails it ends with no suggestions at all. So a
suggestion never reaches anyone without its test.
"""

import json
from typing import Annotated, Final

from pydantic import Field, StringConstraints, ValidationError

from harness.agents.analyst import ANALYST_KIND
from harness.core import CoreModel
from harness.orchestration import AgentProfile
from harness.skills import SkillText

GROWTH_KIND: Final = "agent.growth_advisor"
GROWTH_PURPOSE: Final = "agent_growth_advisor"
"""The LLM purpose its turns are traced and recorded under."""
GROWTH_SKILL: Final = "growth-playbooks"
GROWTH_TOOLS: Final = (
    "insights.preview_digest",
    "query.ask",
    "insights.explain_change",
    "semantic.search",
    "semantic.describe",
    "skills.list_skills",
    "skills.load_skill",
)
MAX_SUGGESTIONS: Final = 3

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TestDesign(CoreModel):
    """How a suggestion is tried before it is rolled out; every field is required."""

    __test__ = False  # not a pytest class

    hypothesis: Text
    primary_metric: Text
    unit: Text
    """What is randomised or matched: customers, orders, stores, cities, weeks."""
    segment: Text
    control: Text
    treatment: Text
    duration: Text
    sample: Text
    success_criterion: Text
    guardrails: tuple[Text, ...] = Field(min_length=1)
    """Metrics that must not get worse."""


class Suggestion(CoreModel):
    title: Text
    opportunity: Text
    evidence: Text
    expected_impact: Text
    test_design: TestDesign


class GrowthAdvice(CoreModel):
    summary: Text
    suggestions: tuple[Suggestion, ...] = Field(default=(), max_length=MAX_SUGGESTIONS)
    unchecked: str = ""


def _strip_fence(answer: str) -> str:
    text = answer.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


def parse_advice(answer: str) -> GrowthAdvice:
    """The advice in ``answer``; raises ``ValueError`` saying what is wrong."""
    try:
        data = json.loads(_strip_fence(answer))
    except json.JSONDecodeError as e:
        raise ValueError(f"the answer must be the advice as JSON only ({e.msg})") from e
    try:
        return GrowthAdvice.model_validate(data)
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'answer'}: {err['msg']}"
            for err in e.errors()[:5]
        )
        raise ValueError(
            "every suggestion needs a complete test_design "
            f"(and at most {MAX_SUGGESTIONS} suggestions): {problems}"
        ) from e


def check_advice(answer: str) -> str | None:
    """The Growth Advisor's finish check: why ``answer`` can't be accepted, or None."""
    try:
        parse_advice(answer)
    except ValueError as e:
        return str(e)
    return None


def advice_or_note(answer: str) -> GrowthAdvice:
    """The advice in a finished task's answer; a partial answer assembled from what the agent
    saw (not advice) becomes advice with no suggestions and that text as what is unchecked."""
    try:
        return parse_advice(answer)
    except ValueError:
        return GrowthAdvice(
            summary="The advisor stopped before it had advice with a complete test design.",
            unchecked=answer,
        )


def growth_task(domain: str | None, focus: str) -> str:
    """What the Growth Advisor is asked for a request for advice."""
    where = f" in the {domain} domain" if domain else ""
    ask = f"Suggest up to three growth actions to test{where}, from the open opportunities."
    return f"{ask} Focus: {focus}" if focus.strip() else ask


def growth_profile(skill: SkillText, *, turn_max_tokens: int) -> AgentProfile:
    """The Growth Advisor as it runs now: its skill's active instructions; it may hand a
    "why" to the Analyst (P9.6)."""
    return AgentProfile(
        kind=GROWTH_KIND,
        purpose=GROWTH_PURPOSE,
        instructions=skill.instructions,
        tools=GROWTH_TOOLS,
        turn_max_tokens=turn_max_tokens,
        delegates=(ANALYST_KIND,),
    )
