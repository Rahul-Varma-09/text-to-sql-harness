"""Replayed agent trajectories (P9.4): an agent's model turns, recorded in order, served back
turn by turn. Each turn names what the agent must have just seen (the result of a given tool,
the stop request, or nothing for the first turn), so replaying checks the tool order as it
goes: an agent that calls something else gets a ``TrajectoryMismatchError`` instead of a reply.

A trajectory is a JSON file::

    {"agent": "agent.analyst", "purpose": "agent_analyst", "recorded": "hand-written",
     "question": "...", "settings": {"analyst_max_steps": 2},
     "turns": [{"after": null, "reply": {<agent step>}},
               {"after": "query.ask", "reply": {...}},
               {"after": "<stop>", "reply": {...}}],
     "expect": {"tools": [...], "partial": false, "stopped": null, "answer_starts": "..."}}

``after`` is the tool whose result the turn answers, ``<stop>`` for the wrap-up after a budget
stop, null for the first turn. Replies are the agent's JSON steps.
"""

import json
from pathlib import Path
from typing import Any, Final

from pydantic import Field, JsonValue

from harness.core import CoreModel, LlmRequest

STOP: Final = "<stop>"
TRAJECTORIES: Final = Path(__file__).resolve().parents[1] / "tests" / "trajectories"


class TrajectoryMismatchError(AssertionError):
    """The agent didn't do what the recorded trajectory did."""


class Turn(CoreModel):
    after: str | None
    reply: dict[str, JsonValue]


class Expect(CoreModel):
    tools: tuple[str, ...]
    partial: bool
    stopped: str | None = None
    answer_starts: str


class Trajectory(CoreModel):
    agent: str
    purpose: str
    recorded: str
    question: str
    settings: dict[str, Any] = Field(default_factory=dict)
    turns: tuple[Turn, ...]
    expect: Expect

    @classmethod
    def load(cls, path: Path) -> Trajectory:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


def trajectories(agent: str) -> dict[str, Trajectory]:
    """Every recorded trajectory of ``agent`` (``agent.analyst`` -> tests/trajectories/analyst)."""
    folder = TRAJECTORIES / agent.removeprefix("agent.")
    return {p.stem: Trajectory.load(p) for p in sorted(folder.glob("*.json"))}


class TrajectoryReplay:
    """An LLM responder for the trajectory's purpose: the next recorded reply, once the request
    shows the agent got where the recording did."""

    def __init__(self, trajectory: Trajectory) -> None:
        self.trajectory = trajectory
        self.served = 0
        self.requests: list[LlmRequest] = []

    @property
    def remaining(self) -> int:
        return len(self.trajectory.turns) - self.served

    def __call__(self, request: LlmRequest) -> str:
        self.requests.append(request)
        if self.served >= len(self.trajectory.turns):
            raise TrajectoryMismatchError(
                f"turn {self.served + 1}: the recording has only {len(self.trajectory.turns)}"
            )
        turn = self.trajectory.turns[self.served]
        last = request.messages[-1].content
        if turn.after is None:
            ok = self.served == 0 and last.startswith("Your task:")
            wanted = "the task"
        elif turn.after == STOP:
            ok = last.startswith("You must stop now")
            wanted = "the stop request"
        else:
            ok = last.startswith(f"Result of {turn.after}:")
            wanted = f"the result of {turn.after}"
        if not ok:
            raise TrajectoryMismatchError(
                f"turn {self.served + 1}: expected {wanted}, the agent sent {last[:120]!r}"
            )
        self.served += 1
        return json.dumps(turn.reply)
