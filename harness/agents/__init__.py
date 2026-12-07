"""The agents (P9): their profiles, and how the rest of the system hands work to them."""

from harness.agents.analyst import (
    ANALYST_KIND,
    ANALYST_PURPOSE,
    ANALYST_SKILL,
    ANALYST_TOOLS,
    analyst_profile,
)
from harness.agents.growth import (
    GROWTH_KIND,
    GROWTH_PURPOSE,
    GROWTH_SKILL,
    GROWTH_TOOLS,
    GrowthAdvice,
    Suggestion,
    TestDesign,
    advice_or_note,
    check_advice,
    growth_profile,
    parse_advice,
)
from harness.agents.investigator import AgentInvestigator, agent_principal, deadline_budget

__all__ = [
    "ANALYST_KIND",
    "ANALYST_PURPOSE",
    "ANALYST_SKILL",
    "ANALYST_TOOLS",
    "GROWTH_KIND",
    "GROWTH_PURPOSE",
    "GROWTH_SKILL",
    "GROWTH_TOOLS",
    "AgentInvestigator",
    "GrowthAdvice",
    "Suggestion",
    "TestDesign",
    "advice_or_note",
    "agent_principal",
    "analyst_profile",
    "check_advice",
    "deadline_budget",
    "growth_profile",
    "parse_advice",
]
