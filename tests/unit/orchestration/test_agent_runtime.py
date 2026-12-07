"""The agent runtime loop (P9.3) on fakes: it finishes, it stops at every budget, the circuit
breaker trips, and a task stopped early still answers, partially."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from pydantic import JsonValue, SecretStr

from app.container import build_container
from harness.config import Settings
from harness.core import (
    Budget,
    FakeClock,
    LlmRequest,
    LlmResponse,
    LlmUnavailableError,
    LlmUsage,
    Principal,
    PrincipalKind,
    Role,
    TaskEnvelope,
    TaskStatus,
)
from harness.governance import Decision, Effect, GatewayResult, Reason, ToolDescription
from harness.observability import Telemetry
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


# ------------------------------------------------------------------ finishing


async def test_a_task_calls_tools_then_finishes() -> None:
    rig = Rig(
        Model(SEARCH, step("call_tool", tool="insights.explain_change", args={"q": "x"}), FINISH)
    )
    result = await rig.run()
    assert (result.partial, result.summary) == (
        False,
        "Revenue fell because Pune's orders dropped.",
    )
    out = result.output
    assert (out["steps"], out["stopped"], out["input_tokens"], out["output_tokens"]) == (
        3,
        None,
        300,
        150,
    )
    assert [c["tool"] for c in out["tools_called"]] == [
        "semantic.search",
        "insights.explain_change",
    ]
    assert [t for t, _ in rig.gateway.calls] == ["semantic.search", "insights.explain_change"]
    assert [n["kind"] for n in rig.notes] == ["plan", "plan", "plan"]  # each turn's thought
    # every turn after the first sees the last result
    assert rig.model.requests[1].messages[-1].content.startswith("Result of semantic.search:")


def test_the_prompt_lists_only_the_tools_the_profile_and_scopes_allow() -> None:
    rig = Rig(Model(FINISH))
    system = rig.runtime.system(envelope())
    assert "`semantic.search`" in system
    assert "`insights.explain_change`" in system
    assert "`query.ask`" not in system  # not the profile's
    narrow = envelope().model_copy(update={"scopes": frozenset({"semantic.search"})})
    assert [t.name for t in rig.runtime.tools_for(narrow)] == ["semantic.search"]


# ------------------------------------------------------------------ budgets


async def test_running_out_of_steps_gives_a_wrap_up_answer_marked_partial() -> None:
    searches = [step("call_tool", tool="semantic.search", args={"q": f"q{i}"}) for i in range(3)]
    wrap_up = step("finish", answer="Probably Pune; the city split is still unchecked.")
    rig = Rig(Model(*searches, wrap_up))
    result = await rig.run(envelope(max_steps=3))
    assert result.partial
    assert result.summary == "Probably Pune; the city split is still unchecked."
    assert (result.output["stopped"], result.output["steps"]) == ("used all 3 steps", 4)
    assert len(rig.gateway.calls) == 3
    assert "You must stop now (used all 3 steps)" in rig.model.requests[-1].messages[-1].content
    assert rig.notes[-1]["kind"] == "stopped"


async def test_running_out_of_input_tokens_stops_before_the_turn_that_wont_fit() -> None:
    searches = [step("call_tool", tool="semantic.search", args={"q": f"q{i}"}) for i in range(5)]
    rig = Rig(Model(*searches, input_tokens=1000))
    result = await rig.run(envelope(max_input_tokens=2500))
    assert result.partial
    assert result.output["steps"] == 2  # a third turn would pass 2,500
    assert result.output["stopped"].startswith("the next turn wouldn't fit")
    # no room left for a wrap-up turn: the answer is assembled from what was found
    assert result.summary.startswith("Stopped before finishing")
    assert "semantic.search:" in result.output["answer"]
    assert len(rig.model.requests) == 2


async def test_output_tokens_are_a_budget_too() -> None:
    rig = Rig(
        Model(SEARCH, step("call_tool", tool="semantic.search", args={"q": "b"}), output_tokens=400)
    )
    result = await rig.run(envelope(max_output_tokens=700))
    assert result.output["stopped"] == "used its 700 output tokens"
    assert result.partial


async def test_no_turn_starts_at_the_deadline() -> None:
    clock = FakeClock(NOW)
    rig = Rig(Model(SEARCH), clock=clock)
    result = await rig.run(envelope(deadline=NOW + timedelta(seconds=3)))  # inside the 5 s margin
    assert (result.output["stopped"], result.output["steps"], result.partial) == (
        "reached its deadline",
        0,
        True,
    )
    assert rig.model.requests == []


# ------------------------------------------------------------------ the circuit breaker


async def test_refused_tools_trip_the_breaker() -> None:
    gateway = Gateway(semantic_search=(Decision.DENIED, Reason.POLICY_DENIED))
    rig = Rig(
        Model(*[step("call_tool", tool="semantic.search", args={"q": f"q{i}"}) for i in range(5)]),
        gateway,
    )
    result = await rig.run()
    assert result.output["stopped"] == "circuit breaker: 3 failures in a row"
    assert len(gateway.calls) == 3
    assert result.summary.startswith("Stopped before finishing")  # no wrap-up after a breaker
    assert "denied: policy_denied" in result.output["answer"]


async def test_unusable_model_answers_trip_the_breaker() -> None:
    rig = Rig(Model("not json", '{"thought": "x"}', LlmUnavailableError("down")))
    result = await rig.run()
    assert result.output["stopped"] == "circuit breaker: 3 failures in a row"
    assert "wasn't a usable action" in rig.model.requests[1].messages[-1].content


async def test_a_success_resets_the_failure_count() -> None:
    gateway = Gateway(insights_explain_change=(Decision.FAILED, Reason.TOOL_FAILED))
    explain = [
        step("call_tool", tool="insights.explain_change", args={"q": f"q{i}"}) for i in range(2)
    ]
    rig = Rig(Model(*explain, SEARCH, *explain[::-1], FINISH), gateway)
    result = await rig.run(envelope(max_steps=10))
    assert (result.partial, result.output["stopped"]) == (False, None)


async def test_repeating_the_same_call_trips_the_breaker() -> None:
    rig = Rig(Model(SEARCH))  # the same call, every turn
    result = await rig.run()
    assert (
        result.output["stopped"]
        == "circuit breaker: called semantic.search with the same arguments again"
    )
    assert len(rig.gateway.calls) == 2  # AGENT_REPEAT_LIMIT


async def test_a_revoked_token_stops_the_task_at_once() -> None:
    gateway = Gateway(semantic_search=(Decision.DENIED, Reason.TOKEN_REVOKED))
    rig = Rig(Model(SEARCH, FINISH), gateway)
    result = await rig.run()
    assert result.output["stopped"] == "its token can't be used any more (token_revoked)"
    assert (result.partial, len(rig.model.requests)) == (True, 1)  # no wrap-up: nothing may run


async def test_a_used_up_tool_budget_stops_the_task() -> None:
    gateway = Gateway(semantic_search=(Decision.DENIED, Reason.BUDGET_EXHAUSTED))
    result = await Rig(Model(SEARCH, FINISH), gateway).run()
    assert result.output["stopped"] == "used its tool budget"


async def test_tools_outside_the_profile_never_reach_the_gateway() -> None:
    rig = Rig(
        Model(
            step("call_tool", tool="query.ask", args={"q": "x"}),
            step("call_tool", tool="semantic.search", args="[1, 2]"),
            FINISH,
        )
    )
    result = await rig.run()
    assert rig.gateway.calls == []
    assert result.partial is False
    messages = [m.content for m in rig.model.requests[2].messages]
    assert any("isn't one of your tools" in m for m in messages)
    assert any("aren't a JSON object" in m for m in messages)


async def test_a_held_call_is_reported_not_counted_as_a_failure() -> None:
    gateway = Gateway(semantic_search=(Decision.HELD, Reason.APPROVAL_REQUIRED))
    rig = Rig(Model(SEARCH, FINISH), gateway)
    result = await rig.run()
    assert result.partial is False
    assert "Held for a person's approval (approval-1)" in rig.model.requests[1].messages[-1].content


# ------------------------------------------------------------------ reading


async def test_the_board_is_read_through_the_tasks_own_scope() -> None:
    rig = Rig(Model(step("read_board"), FINISH))
    await rig.run()
    assert rig.board.asked == [ASHA]
    assert '"kind": "agent.tester"' in rig.model.requests[1].messages[-1].content


async def test_long_tool_results_are_cut() -> None:
    rig = Rig(Model(SEARCH, FINISH))
    await rig.run()
    shown = rig.model.requests[1].messages[-1].content
    assert shown.endswith("…(cut)")
    assert len(shown) < 300


# ------------------------------------------------------------------ on the governed path


async def test_an_agent_task_runs_through_the_governed_orchestrator(
    settings: Settings, telemetry: Telemetry
) -> None:
    container = build_container(settings, telemetry=telemetry)
    await container.sync_skills()
    model = Model(
        step("call_tool", tool="skills.load_skill", args={"name": "forecast-explainer"}), FINISH
    )
    profile = PROFILE.model_copy(update={"tools": ("skills.load_skill",)})
    runtime = container.agent(profile)
    runtime._llm = model
    container.task_handlers[profile.kind] = runtime.handler()
    orchestrator = container.orchestrators["interactive"]
    issued = await container.tool_tokens.issue(
        ASHA, frozenset({"skills.*"}), budget_units=20, by=ASHA
    )
    run = await orchestrator.submit(
        envelope().model_copy(update={"scopes": frozenset({"skills.*"})}), issued.token
    )
    done = await orchestrator.wait(run.envelope.task_id, 5.0)
    assert done.status is TaskStatus.SUCCEEDED, done.error
    assert done.result is not None
    assert done.result.output["tools_called"] == [
        {"tool": "skills.load_skill", "decision": "allowed", "reason": "ok"}
    ]
    assert done.steps == 1  # one governed tool call
    # the loaded skill's instructions came back through the real gateway
    assert "Forecast explanation" in model.requests[1].messages[-1].content
