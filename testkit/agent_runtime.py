"""The agent runtime rig (P9.2): a scripted model, a recording gateway, a task board and envelopes.
Shared by the runtime tests and the security suite."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import JsonValue, SecretStr

from harness.core import (
    Budget,
    FakeClock,
    LlmRequest,
    LlmResponse,
    LlmUsage,
    Principal,
    PrincipalKind,
    Role,
    TaskEnvelope,
)
from harness.governance import Decision, Effect, GatewayResult, Reason, ToolDescription
from harness.orchestration import AgentLimits, AgentProfile, AgentRuntime, TaskContext

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
ASHA = Principal(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.ANALYST}),
)
PROFILE = AgentProfile(
    kind="agent.tester",
    purpose="agent_tester",
    instructions="You investigate why metrics move.",
    tools=("insights.explain_change", "semantic.search", "skills.load_skill"),
    turn_max_tokens=800,
)
LIMITS = AgentLimits(
    breaker_failures=3,
    repeat_limit=2,
    chars_per_token=4,
    observation_chars=200,
    final_reserve_tokens=1000,
    deadline_margin_s=5,
    delegate_wait_s=60,
)


def tool(name: str) -> ToolDescription:
    return ToolDescription(
        name=name,
        version="1.0.0",
        summary=f"{name} does its thing.",
        description="",
        effect=Effect.READ,
        needs_approval=False,
        roles=(Role.ANALYST,),
        budget_units=1,
        sensitive_fields=(),
        input_schema={"properties": {"q": {"type": "string"}}},
        output_schema={},
        examples=(),
    )


CATALOGUE = [
    tool(n)
    for n in ("insights.explain_change", "semantic.search", "skills.load_skill", "query.ask")
]


def step(
    action: str,
    *,
    tool: str | None = None,
    args: Any = None,
    answer: str | None = None,
    thought: str = "thinking",
) -> str:
    return json.dumps(
        {
            "thought": thought,
            "action": action,
            "tool": tool,
            "arguments_json": None
            if args is None
            else (args if isinstance(args, str) else json.dumps(args)),
            "answer": answer,
        }
    )


class Model:
    """Answers with the scripted replies in turn (the last one repeats); fixed token use."""

    def __init__(
        self, *replies: str | Exception, input_tokens: int = 100, output_tokens: int = 50
    ) -> None:
        self.replies = list(replies)
        self.requests: list[LlmRequest] = []
        self.input_tokens, self.output_tokens = input_tokens, output_tokens

    async def complete(self, request: LlmRequest) -> LlmResponse:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return LlmResponse(
            text=reply,
            model="fake",
            stop_reason="end_turn",
            usage=LlmUsage(input_tokens=self.input_tokens, output_tokens=self.output_tokens),
        )


class Gateway:
    """Answers each tool call with ``outcomes[tool]`` (allowed with ``{"ok": n}`` by default)."""

    def __init__(self, **outcomes: tuple[Decision, Reason]) -> None:
        self.outcomes = outcomes
        self.calls: list[tuple[str, Mapping[str, Any]]] = []

    async def call(self, token: str, tool: str, arguments: Mapping[str, Any]) -> GatewayResult:
        self.calls.append((tool, dict(arguments)))
        decision, reason = self.outcomes.get(tool.replace(".", "_"), (Decision.ALLOWED, Reason.OK))
        return GatewayResult(
            call_id=f"c{len(self.calls)}",
            tool=tool,
            decision=decision,
            reason=reason,
            output={"ok": len(self.calls), "big": "x" * 500}
            if decision is Decision.ALLOWED
            else None,
            message="" if decision is Decision.ALLOWED else "refused",
            approval_id="approval-1" if decision is Decision.HELD else None,
        )


@dataclass
class Task:
    task_id: Any
    kind: str
    status: str


class Board:
    def __init__(self) -> None:
        self.asked: list[Principal | None] = []

    def tasks(self, *, for_: Principal | None = None) -> Sequence[Task]:
        self.asked.append(for_)
        return [Task(uuid4(), "agent.tester", "running")]


def envelope(**budget: Any) -> TaskEnvelope:
    limits: dict[str, Any] = {"max_steps": 6, "max_input_tokens": 100_000, **budget}
    return TaskEnvelope(
        kind="agent.tester",
        principal=ASHA,
        inputs={"task": "Why did revenue fall last week?"},
        scopes=frozenset({"insights.*", "semantic.search", "skills.*"}),
        budget=Budget(**limits),
        created_at=NOW,
    )


class Rig:
    def __init__(
        self, model: Model, gateway: Gateway | None = None, clock: FakeClock | None = None
    ) -> None:
        self.model = model
        self.gateway = gateway or Gateway()
        self.board = Board()
        self.clock = clock or FakeClock(NOW)
        self.notes: list[dict[str, JsonValue]] = []
        self.runtime = AgentRuntime(PROFILE, model, CATALOGUE, self.board, self.clock, LIMITS)

    async def run(self, env: TaskEnvelope | None = None) -> Any:
        env = env or envelope()

        async def append(kind: str, payload: dict[str, JsonValue]) -> None:
            if kind == "noted":
                self.notes.append(payload)

        ctx = TaskContext(env, SecretStr("task-token"), self.gateway, append)
        return await self.runtime.run(env, ctx)


SEARCH = step("call_tool", tool="semantic.search", args={"q": "revenue"})
FINISH = step("finish", answer="Revenue fell because Pune's orders dropped.")
