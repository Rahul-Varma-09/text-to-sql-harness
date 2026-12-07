"""Delegation between agents (P9.6): an agent hands a sub-task to another agent as a child
task. The child acts for the same person, starts from the parent task's token, and never gets
more than the parent has left: more steps than are left, tools the parent's token lacks, or a
nesting deeper than GOV_DELEGATION_MAX_DEPTH are refused, and the refusal goes back to the
model."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from pydantic import JsonValue, SecretStr

from app.container import Container, build_container
from harness.config import Settings
from harness.core import (
    AccessDeniedError,
    Budget,
    FakeClock,
    LlmRequest,
    LlmResponse,
    LlmUsage,
    Principal,
    PrincipalKind,
    Role,
    TaskEnvelope,
    TaskResult,
    TaskRun,
    TaskStatus,
)
from harness.governance import Decision, Effect, GatewayResult, Reason, ToolDescription
from harness.observability import Telemetry
from harness.orchestration import (
    AgentLimits,
    AgentProfile,
    AgentRuntime,
    TaskContext,
    acting_for,
)

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
ASHA = Principal(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.ANALYST}),
)
PARENT = AgentProfile(
    kind="agent.lead",
    purpose="agent_lead",
    instructions="You plan growth work.",
    tools=("skills.load_skill",),
    turn_max_tokens=800,
    delegates=("agent.helper",),
)
HELPER = AgentProfile(
    kind="agent.helper",
    purpose="agent_helper",
    instructions="You answer sub-questions.",
    tools=("skills.load_skill", "skills.list_skills"),
    turn_max_tokens=800,
)
LIMITS = AgentLimits(
    breaker_failures=3,
    repeat_limit=2,
    chars_per_token=4,
    observation_chars=2000,
    final_reserve_tokens=1000,
    deadline_margin_s=5,
    delegate_wait_s=60,
)
CATALOGUE = [
    ToolDescription(
        name="skills.load_skill",
        version="1.0.0",
        summary="Loads a skill.",
        description="",
        effect=Effect.READ,
        needs_approval=False,
        roles=(Role.ANALYST,),
        budget_units=1,
        sensitive_fields=(),
        input_schema={"properties": {"name": {"type": "string"}}},
        output_schema={},
        examples=(),
    )
]


def step(
    action: str, *, tool: str | None = None, args: Any = None, answer: str | None = None
) -> str:
    return json.dumps(
        {
            "thought": f"{action} {tool or ''}".strip(),
            "action": action,
            "tool": tool,
            "arguments_json": None if args is None else json.dumps(args),
            "answer": answer,
        }
    )


class Model:
    def __init__(self, *replies: str, input_tokens: int = 100) -> None:
        self.replies = list(replies)
        self.requests: list[LlmRequest] = []
        self.input_tokens = input_tokens

    async def complete(self, request: LlmRequest) -> LlmResponse:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return LlmResponse(
            text=reply,
            model="fake",
            stop_reason="end_turn",
            usage=LlmUsage(input_tokens=self.input_tokens, output_tokens=50),
        )


class Gateway:
    async def call(self, token: str, tool: str, arguments: Mapping[str, Any]) -> GatewayResult:
        return GatewayResult(
            call_id="c1", tool=tool, decision=Decision.ALLOWED, reason=Reason.OK, output={}
        )


class Board:
    def tasks(self, *, for_: Principal | None = None) -> list[Any]:
        return []


class Delegator:
    """Records what was submitted; the child answers at once."""

    def __init__(self, refuse: Exception | None = None) -> None:
        self.submitted: list[tuple[TaskEnvelope, str]] = []
        self.refuse = refuse

    async def submit(self, envelope: TaskEnvelope, token: str) -> TaskRun:
        if self.refuse is not None:
            raise self.refuse
        self.submitted.append((envelope, token))
        return self._run(envelope, TaskStatus.QUEUED)

    async def wait(self, task_id: UUID, timeout_s: float) -> TaskRun:
        (envelope,) = [e for e, _ in self.submitted if e.task_id == task_id]
        return self._run(envelope, TaskStatus.SUCCEEDED)

    @staticmethod
    def _run(envelope: TaskEnvelope, status: TaskStatus) -> TaskRun:
        result = TaskResult(
            output={
                "answer": "Pune's app orders fell.",
                "stopped": None,
                "input_tokens": 700,
                "output_tokens": 90,
                "tool_units": 3,
            },
            summary="Pune's app orders fell.",
        )
        return TaskRun(
            envelope=envelope,
            status=status,
            token_id="child-token",
            submitted_at=NOW,
            result=result if status is TaskStatus.SUCCEEDED else None,
        )


LEAD = acting_for("agent.lead", "Lead", ASHA)
FINISH = step("finish", answer="Test a bundle in Pune.")


def envelope(**budget: Any) -> TaskEnvelope:
    limits: dict[str, Any] = {
        "max_steps": 6,
        "max_input_tokens": 10_000,
        "max_output_tokens": 2_000,
        "max_tool_units": 20,
        "deadline": NOW + timedelta(seconds=300),
        **budget,
    }
    return TaskEnvelope(
        kind=PARENT.kind,
        principal=LEAD,
        inputs={"task": "Find a growth action."},
        scopes=frozenset({"skills.*"}),
        budget=Budget(**limits),
        created_at=NOW,
    )


async def run(model: Model, delegator: Delegator | None, env: TaskEnvelope | None = None) -> Any:
    runtime = AgentRuntime(
        PARENT, model, CATALOGUE, Board(), FakeClock(NOW), LIMITS, delegator=delegator
    )
    env = env or envelope()
    notes: list[dict[str, JsonValue]] = []

    async def append(kind: str, payload: dict[str, JsonValue]) -> None:
        notes.append(payload)

    return await runtime.run(env, TaskContext(env, SecretStr("parent-token"), Gateway(), append))


# ------------------------------------------------------------------ on fakes


async def test_a_child_gets_at_most_what_the_parent_has_left() -> None:
    delegator = Delegator()
    model = Model(step("delegate", tool="agent.helper", args={"task": "Why is Pune low?"}), FINISH)
    parent = envelope()
    result = await run(model, delegator, parent)
    ((child, token),) = delegator.submitted
    assert token == "parent-token"  # started with the parent task's own token
    assert (child.parent_task_id, child.delegation_depth) == (parent.task_id, 1)
    assert child.scopes == parent.scopes  # the parent's tools unless it asks for fewer
    assert child.inputs == {"task": "Why is Pune low?", "delegated_by": "agent.lead"}
    # it acts for the same person, as its own agent
    assert (child.principal.subject_id, child.principal.on_behalf_of) == (
        "agent-helper",
        ASHA.subject_id,
    )
    assert child.principal.roles == ASHA.roles
    # its budget: what was left after the parent's one turn, ending before the parent's deadline
    budget = child.budget
    assert (budget.max_steps, budget.max_input_tokens, budget.max_output_tokens) == (5, 9900, 1950)
    assert budget.max_tool_units == 20
    assert budget.deadline is not None
    assert parent.budget.deadline is not None
    assert budget.deadline < parent.budget.deadline
    assert budget.fits_within(parent.budget)
    # the child's answer came back, and its spend counts as the parent's
    assert "Pune's app orders fell." in model.requests[1].messages[-1].content
    out = result.output
    assert (out["input_tokens"], out["output_tokens"], out["tool_units"]) == (900, 190, 3)
    assert out["tools_called"][0]["tool"] == "delegate:agent.helper"
    assert result.partial is False


async def test_a_child_asking_for_more_than_is_left_is_refused_before_it_is_submitted() -> None:
    delegator = Delegator()
    ask = step("delegate", tool="agent.helper", args={"task": "Dig in.", "max_steps": 6})
    model = Model(ask, FINISH)
    await run(model, delegator)
    assert delegator.submitted == []
    refusal = model.requests[1].messages[-1].content
    assert refusal.startswith("Result of delegate: Not delegated")
    assert "at most the 5 steps you have left" in refusal


async def test_only_the_kinds_a_profile_lists_can_be_delegated_to() -> None:
    delegator = Delegator()
    model = Model(step("delegate", tool="agent.analyst", args={"task": "Why?"}), FINISH)
    await run(model, delegator)
    assert delegator.submitted == []
    assert "you may: agent.helper" in model.requests[1].messages[-1].content


async def test_a_refused_child_is_a_failure_reported_to_the_model() -> None:
    delegator = Delegator(refuse=AccessDeniedError("a task can't be given tools ..."))
    model = Model(step("delegate", tool="agent.helper", args={"task": "Why?"}), FINISH)
    result = await run(model, delegator)
    assert "agent.helper refused: a task can't be given tools" in (
        model.requests[1].messages[-1].content
    )
    assert result.output["tools_called"][0]["decision"] == "denied"


async def test_without_a_delegator_the_prompt_offers_no_delegation() -> None:
    model = Model(FINISH)
    await run(model, None)
    assert "`delegate`" not in model.requests[0].system
    model = Model(FINISH)
    await run(model, Delegator())
    assert "`delegate`: hand a sub-task to another agent (`agent.helper`)" in (
        model.requests[0].system
    )


# ------------------------------------------------------------------ on the governed path


class Governed:
    """A real container: both agents registered on its governed orchestrator."""

    def __init__(self, settings: Settings, telemetry: Telemetry, helper: AgentProfile) -> None:
        self.container: Container = build_container(settings, telemetry=telemetry)
        self.lead_model = Model(FINISH)
        self.helper_model = Model(FINISH)
        lead = self.container.agent(PARENT)
        lead._llm = self.lead_model
        child = self.container.agent(helper)
        child._llm = self.helper_model
        self.orchestrator = self.container.orchestrators["interactive"]
        inner: Any = self.orchestrator.inner
        inner.register(PARENT.kind, lead.handler())
        inner.register(helper.kind, child.handler())

    async def run(self, scopes: frozenset[str]) -> TaskRun:
        await self.container.sync_skills()
        issued = await self.container.tool_tokens.issue(
            ASHA, frozenset({"skills.*"}), budget_units=20, by=ASHA
        )
        env = envelope(deadline=datetime.now(UTC) + timedelta(seconds=60)).model_copy(
            update={"scopes": scopes}
        )
        await self.orchestrator.submit(env, issued.token)
        done = await self.orchestrator.wait(env.task_id, 10.0)
        assert done.status is TaskStatus.SUCCEEDED, done.error
        return done


def tools_called(run: TaskRun) -> list[dict[str, Any]]:
    assert run.result is not None
    calls: list[dict[str, Any]] = json.loads(json.dumps(run.result.output["tools_called"]))
    return calls


async def test_a_child_runs_on_a_token_delegated_from_its_parents(
    settings: Settings, telemetry: Telemetry
) -> None:
    rig = Governed(settings, telemetry, HELPER)
    load = step("call_tool", tool="skills.load_skill", args={"name": "forecast-explainer"})
    rig.lead_model.replies = [
        step("delegate", tool="agent.helper", args={"task": "Load the explainer."}),
        FINISH,
    ]
    rig.helper_model.replies = [load, step("finish", answer="Loaded: it explains forecasts.")]
    done = await rig.run(frozenset({"skills.load_skill"}))
    assert done.result is not None
    (call,) = tools_called(done)
    assert call == {
        "tool": "delegate:agent.helper",
        "task_id": call["task_id"],
        "decision": "allowed",
        "reason": "succeeded",
    }
    child = await rig.orchestrator.get(UUID(call["task_id"]))
    assert (child.envelope.principal.on_behalf_of, child.envelope.delegation_depth) == (
        ASHA.subject_id,
        1,
    )
    # the child's tool call went through the gateway on its own, delegated token
    assert child.result is not None
    assert child.result.output["tools_called"] == [
        {"tool": "skills.load_skill", "decision": "allowed", "reason": "ok"}
    ]
    parent = await rig.orchestrator.get(done.envelope.task_id)
    issued = [
        e
        for e in await rig.container.stores.audit.entries(action_prefix="governance.token.issued")
        if e.subject == child.token_id
    ]
    assert parent.token_id in issued[0].details["lineage"]  # type: ignore[operator]
    assert done.result.output["tool_units"] == 1  # the child's spend counts as the parent's
    assert "Loaded: it explains forecasts." in rig.lead_model.requests[1].messages[-1].content


async def test_an_over_scoped_child_is_refused(settings: Settings, telemetry: Telemetry) -> None:
    rig = Governed(settings, telemetry, HELPER)
    over = {"task": "List every skill.", "tools": ["skills.load_skill", "skills.list_skills"]}
    rig.lead_model.replies = [step("delegate", tool="agent.helper", args=over), FINISH]
    done = await rig.run(frozenset({"skills.load_skill"}))  # the parent can't list skills
    assert done.result is not None
    (call,) = tools_called(done)
    assert (call["decision"], call["reason"]) == ("denied", "refused")
    refusal = rig.lead_model.requests[1].messages[-1].content
    assert "agent.helper refused: a task can't be given tools its submitter's token lacks" in (
        refusal
    )
    assert rig.helper_model.requests == []  # the child never ran


async def test_a_grandchild_past_the_max_depth_is_refused(
    settings: Settings, telemetry: Telemetry
) -> None:
    assert settings.governance.delegation_max_depth == 2  # user -> agent -> sub-agent
    nested = HELPER.model_copy(update={"delegates": ("agent.helper",)})
    rig = Governed(settings, telemetry, nested)
    rig.lead_model.replies = [
        step("delegate", tool="agent.helper", args={"task": "Go one level down."}),
        FINISH,
    ]
    rig.helper_model.replies = [
        step("delegate", tool="agent.helper", args={"task": "And another."}),
        step("finish", answer="I couldn't go deeper."),
    ]
    done = await rig.run(frozenset({"skills.load_skill"}))
    assert done.result is not None
    child_answer = rig.lead_model.requests[1].messages[-1].content
    assert "I couldn't go deeper." in child_answer
    refusal = rig.helper_model.requests[1].messages[-1].content
    assert "agent.helper refused:" in refusal
    assert "a token may be delegated at most 2 times" in refusal


def test_an_agent_acting_for_an_agent_acts_for_its_user() -> None:
    helper = acting_for("agent.helper", "Helper", LEAD)
    assert (helper.subject_id, helper.on_behalf_of, helper.roles) == (
        "agent-helper",
        ASHA.subject_id,
        ASHA.roles,
    )


@pytest.mark.parametrize("args", [None, {"task": ""}, {"task": "x", "tools": "all"}])
async def test_a_delegation_needs_a_task_and_tool_names(args: Any) -> None:
    delegator = Delegator()
    model = Model(step("delegate", tool="agent.helper", args=args), FINISH)
    await run(model, delegator)
    assert delegator.submitted == []
    assert "Not delegated" in model.requests[1].messages[-1].content
