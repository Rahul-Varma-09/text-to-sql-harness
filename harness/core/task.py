"""TaskEnvelope: a unit of governed work handed to an orchestrator (P6.7) or agent (P9)."""

from typing import Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, JsonValue, NonNegativeInt, PositiveInt, model_validator

from harness.core._base import CoreModel, DottedName, NonEmptyStr
from harness.core.principal import Principal


class Budget(CoreModel):
    """Hard limits for one task. Values come from settings (``AGENT_<NAME>_*``)."""

    max_steps: PositiveInt
    max_input_tokens: PositiveInt
    max_output_tokens: PositiveInt | None = None
    max_tool_units: PositiveInt | None = None
    """What the task's tool calls may cost (its token's budget, P6.7); none: the default."""
    deadline: AwareDatetime | None = None

    def fits_within(self, other: Budget) -> bool:
        """True when every limit here is no looser than ``other``'s (delegation narrows)."""

        def within[T: (int, AwareDatetime)](mine: T | None, theirs: T | None) -> bool:
            return theirs is None or (mine is not None and mine <= theirs)

        return (
            self.max_steps <= other.max_steps
            and self.max_input_tokens <= other.max_input_tokens
            and within(self.max_output_tokens, other.max_output_tokens)
            and within(self.max_tool_units, other.max_tool_units)
            and within(self.deadline, other.deadline)
        )


class TaskEnvelope(CoreModel):
    task_id: UUID = Field(default_factory=uuid4)
    kind: DottedName
    """What to run, e.g. ``insights.sweep`` or ``agent.analyst``."""
    principal: Principal
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    scopes: frozenset[NonEmptyStr]
    """Capability names the task may call through the gateway."""
    budget: Budget
    created_at: AwareDatetime
    parent_task_id: UUID | None = None
    delegation_depth: NonNegativeInt = 0
    trace_id: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _depth_matches_parent(self) -> Self:
        if (self.parent_task_id is None) != (self.delegation_depth == 0):
            raise ValueError("delegation_depth is 0 exactly for tasks without a parent")
        return self
