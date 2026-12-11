"""The Agents page's roster: every agent this deployment runs, with its skill, tools, who it
may delegate to, and the budgets each of its tasks gets (GET admin/agents)."""

from typing import TYPE_CHECKING

from pydantic import BaseModel

from harness.agents import (
    ANALYST_KIND,
    ANALYST_SKILL,
    GROWTH_KIND,
    GROWTH_SKILL,
    STEWARD_KIND,
    STEWARD_SKILL,
    analyst_profile,
    growth_profile,
    steward_profile,
)

if TYPE_CHECKING:
    from app.container import Container


class AgentBudget(BaseModel):
    max_steps: int
    max_input_tokens: int
    max_output_tokens: int
    tool_units: int
    deadline_s: float


class AgentCard(BaseModel):
    kind: str
    name: str
    description: str
    """From the agent's skill."""
    skill: str
    """``name@version`` of the skill version it runs now."""
    tier: str
    tools: list[str]
    delegates: list[str]
    budget: AgentBudget


class AgentRoster(BaseModel):
    agents: list[AgentCard]
    max_concurrent: int
    """In-process tasks that run at once; the rest queue (ORCH_MAX_CONCURRENT)."""
    interactive: str
    """Where tasks someone waits on run (ORCH_INTERACTIVE)."""
    background: str
    """Where scheduled and long tasks run (ORCH_BACKGROUND)."""
    board_size: int
    """Tasks the board keeps, so the furthest back the timeline reaches (ORCH_BOARD_SIZE)."""


def agent_roster(container: Container) -> AgentRoster:
    a = container.settings.agent
    slots = container.skill_slots
    entries = (
        (
            "Analyst",
            ANALYST_SKILL,
            analyst_profile(slots[ANALYST_SKILL], turn_max_tokens=a.analyst_turn_max_tokens),
            AgentBudget(
                max_steps=a.analyst_max_steps,
                max_input_tokens=a.analyst_max_input_tokens,
                max_output_tokens=a.analyst_max_output_tokens,
                tool_units=a.analyst_tool_units,
                deadline_s=a.analyst_deadline_s,
            ),
        ),
        (
            "Growth Advisor",
            GROWTH_SKILL,
            growth_profile(slots[GROWTH_SKILL], turn_max_tokens=a.advisor_turn_max_tokens),
            AgentBudget(
                max_steps=a.advisor_max_steps,
                max_input_tokens=a.advisor_max_input_tokens,
                max_output_tokens=a.advisor_max_output_tokens,
                tool_units=a.advisor_tool_units,
                deadline_s=a.advisor_deadline_s,
            ),
        ),
        (
            "Metadata Steward",
            STEWARD_SKILL,
            steward_profile(slots[STEWARD_SKILL], turn_max_tokens=a.steward_turn_max_tokens),
            AgentBudget(
                max_steps=a.steward_max_steps,
                max_input_tokens=a.steward_max_input_tokens,
                max_output_tokens=a.steward_max_output_tokens,
                tool_units=a.steward_tool_units,
                deadline_s=a.steward_deadline_s,
            ),
        ),
    )
    registered = container.task_handlers
    cards = []
    for name, slot, profile, budget in entries:
        if profile.kind not in registered:
            continue
        skill = slots[slot].current
        cards.append(
            AgentCard(
                kind=profile.kind,
                name=name,
                description=skill.description,
                skill=skill.ref,
                tier=profile.tier.value,
                tools=list(profile.tools),
                delegates=list(profile.delegates),
                budget=budget,
            )
        )
    o = container.settings.orchestration
    return AgentRoster(
        agents=cards,
        max_concurrent=o.max_concurrent,
        interactive=o.interactive,
        background=o.background,
        board_size=o.board_size,
    )


KINDS = (ANALYST_KIND, GROWTH_KIND, STEWARD_KIND)
"""The agent kinds the roster describes; a test holds it to ``Container.task_handlers``."""
