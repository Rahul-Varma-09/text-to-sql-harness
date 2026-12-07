"""The Analyst (P9.4): answers "why" questions (the L3 lane) and runs background
investigations, with the ``root-cause-analysis`` skill as its method. It works only through
governed tools: asking metric questions, splitting a change by its causes, reading the
semantic layer, loading other skills."""

from typing import Final

from harness.orchestration import AgentProfile
from harness.skills import SkillText

ANALYST_KIND: Final = "agent.analyst"
ANALYST_PURPOSE: Final = "agent_analyst"
"""The LLM purpose its turns are traced and recorded under."""
ANALYST_SKILL: Final = "root-cause-analysis"
ANALYST_TOOLS: Final = (
    "query.ask",
    "insights.explain_change",
    "semantic.search",
    "semantic.describe",
    "skills.list_skills",
    "skills.load_skill",
)


def analyst_profile(skill: SkillText, *, turn_max_tokens: int) -> AgentProfile:
    """The Analyst as it runs now: its skill's active instructions (read each time, so a
    promoted version applies to the next investigation)."""
    return AgentProfile(
        kind=ANALYST_KIND,
        purpose=ANALYST_PURPOSE,
        instructions=skill.instructions,
        tools=ANALYST_TOOLS,
        turn_max_tokens=turn_max_tokens,
    )
