"""Contract for the Orchestrator port (P6.7): in-process now, Hermes (P6.8) and Scion (P10)
rerun it.

An implementation's fixture must run the task kinds in ``CONTRACT_HANDLERS`` (registered as
handlers in process; a remote adapter provides equivalents) and record the tool calls its
tasks make in ``tool_calls``.
"""

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import JsonValue, SecretStr

from harness.core import (
    Budget,
    ConflictError,
    HarnessError,
    NotFoundError,
    Orchestrator,
    Principal,
    PrincipalKind,
    Role,
    TaskEnvelope,
    TaskResult,
    TaskStatus,
    TaskToken,
)
from harness.governance import Decision, GatewayResult, Reason
from harness.orchestration import TaskContext, TaskHandler

WHEN = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
TOKEN = TaskToken(token=SecretStr("contract-token-not-a-secret"), token_id="tok-contract")
ASHA = Principal(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.ANALYST}),
)
SETTLE_S = 5.0
"""How long a test waits for a task that should finish at once."""


async def _echo(envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
    return TaskResult(output=dict(envelope.inputs), summary="echoed")


async def _fail(envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
    raise HarnessError("the planned failure")


async def _crash(envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
    raise RuntimeError("password=hunter2")


async def _wait(envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
    await asyncio.sleep(3600)
    return TaskResult()


async def _tools(envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
    decisions: list[JsonValue] = []
    for _ in range(int(str(envelope.inputs.get("calls", 1)))):
        result = await ctx.call("query.ask", {"question": "revenue"})
        decisions.append(result.decision.value)
    return TaskResult(output={"decisions": decisions})


CONTRACT_HANDLERS: Mapping[str, TaskHandler] = {
    "contract.echo": _echo,
    "contract.fail": _fail,
    "contract.crash": _crash,
    "contract.wait": _wait,
    "contract.tools": _tools,
}


class RecordingTools:
    """A gateway stand-in that allows every call and remembers it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, token: str, tool: str, arguments: Mapping[str, Any]) -> GatewayResult:
        self.calls.append((token, tool, dict(arguments)))
        return GatewayResult(
            call_id=f"call-{len(self.calls)}",
            tool=tool,
            decision=Decision.ALLOWED,
            reason=Reason.OK,
        )


def envelope(kind: str = "contract.echo", **changes: Any) -> TaskEnvelope:
    fields: dict[str, Any] = {
        "kind": kind,
        "principal": ASHA,
        "inputs": {"question": "why did revenue drop?", "n": 3},
        "scopes": frozenset({"query.*"}),
        "budget": Budget(max_steps=4, max_input_tokens=1000),
        "created_at": WHEN,
        **changes,
    }
    return TaskEnvelope(**fields)


class OrchestratorContract:
    @pytest.fixture
    def orchestrator(self) -> Orchestrator:
        raise NotImplementedError("override the `orchestrator` fixture")

    @pytest.fixture
    def tool_calls(self) -> list[tuple[str, str, dict[str, Any]]]:
        raise NotImplementedError("override the `tool_calls` fixture")

    @pytest.fixture
    def now(self) -> datetime:
        """The orchestrator's clock reading (deadlines are judged against it)."""
        return WHEN

    def test_satisfies_the_port(self, orchestrator: Orchestrator) -> None:
        assert isinstance(orchestrator, Orchestrator)

    def test_runs_the_contract_kinds(self, orchestrator: Orchestrator) -> None:
        assert set(CONTRACT_HANDLERS) <= orchestrator.kinds()

    async def test_a_task_runs_to_its_result(self, orchestrator: Orchestrator) -> None:
        task = envelope()
        submitted = await orchestrator.submit(task, TOKEN)
        assert submitted.envelope == task
        assert submitted.status in (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.SUCCEEDED)
        done = await orchestrator.wait(task.task_id, SETTLE_S)
        assert done.status is TaskStatus.SUCCEEDED
        assert done.done
        assert done.result == TaskResult(output=dict(task.inputs), summary="echoed")
        assert (done.token_id, done.steps, done.error) == ("tok-contract", 0, None)
        assert done.started_at is not None
        assert done.finished_at is not None
        assert done.submitted_at <= done.started_at <= done.finished_at
        assert await orchestrator.get(task.task_id) == done

    async def test_the_token_is_never_part_of_the_state(self, orchestrator: Orchestrator) -> None:
        task = envelope()
        await orchestrator.submit(task, TOKEN)
        done = await orchestrator.wait(task.task_id, SETTLE_S)
        assert TOKEN.token.get_secret_value() not in done.model_dump_json()

    async def test_an_unknown_task_is_not_found(self, orchestrator: Orchestrator) -> None:
        with pytest.raises(NotFoundError):
            await orchestrator.get(uuid4())

    async def test_an_unknown_kind_is_refused(self, orchestrator: Orchestrator) -> None:
        with pytest.raises(ValueError, match=r"contract\.nothing"):
            await orchestrator.submit(envelope("contract.nothing"), TOKEN)

    async def test_a_task_id_runs_once(self, orchestrator: Orchestrator) -> None:
        task = envelope()
        await orchestrator.submit(task, TOKEN)
        with pytest.raises(ConflictError):
            await orchestrator.submit(task, TOKEN)
        await orchestrator.wait(task.task_id, SETTLE_S)

    async def test_a_failing_task_says_why(self, orchestrator: Orchestrator) -> None:
        task = envelope("contract.fail")
        await orchestrator.submit(task, TOKEN)
        done = await orchestrator.wait(task.task_id, SETTLE_S)
        assert (done.status, done.error, done.result) == (
            TaskStatus.FAILED,
            "the planned failure",
            None,
        )

    async def test_a_crash_is_reported_without_its_details(
        self, orchestrator: Orchestrator
    ) -> None:
        task = envelope("contract.crash")
        await orchestrator.submit(task, TOKEN)
        done = await orchestrator.wait(task.task_id, SETTLE_S)
        assert done.status is TaskStatus.FAILED
        assert done.error is not None
        assert "hunter2" not in done.error

    async def test_wait_returns_at_the_timeout(self, orchestrator: Orchestrator) -> None:
        task = envelope("contract.wait")
        await orchestrator.submit(task, TOKEN)
        still = await orchestrator.wait(task.task_id, 0.05)
        assert still.status in (TaskStatus.QUEUED, TaskStatus.RUNNING)
        await orchestrator.cancel(task.task_id, ASHA)

    async def test_a_running_task_can_be_cancelled_once(self, orchestrator: Orchestrator) -> None:
        task = envelope("contract.wait")
        await orchestrator.submit(task, TOKEN)
        await orchestrator.wait(task.task_id, 0.05)
        cancelled = await orchestrator.cancel(task.task_id, ASHA)
        assert (cancelled.status, cancelled.cancelled_by) == (TaskStatus.CANCELLED, "user:u-asha")
        assert cancelled.finished_at is not None
        with pytest.raises(ConflictError):
            await orchestrator.cancel(task.task_id, ASHA)

    async def test_a_finished_task_cant_be_cancelled(self, orchestrator: Orchestrator) -> None:
        task = envelope()
        await orchestrator.submit(task, TOKEN)
        await orchestrator.wait(task.task_id, SETTLE_S)
        with pytest.raises(ConflictError):
            await orchestrator.cancel(task.task_id, ASHA)

    async def test_tool_calls_use_the_tasks_token_and_count_as_steps(
        self, orchestrator: Orchestrator, tool_calls: list[tuple[str, str, dict[str, Any]]]
    ) -> None:
        task = envelope("contract.tools", inputs={"calls": 3})
        await orchestrator.submit(task, TOKEN)
        done = await orchestrator.wait(task.task_id, SETTLE_S)
        assert done.status is TaskStatus.SUCCEEDED
        assert done.result is not None
        assert done.result.output == {"decisions": ["allowed"] * 3}
        assert done.steps == 3
        assert [(token, tool) for token, tool, _ in tool_calls] == [
            (TOKEN.token.get_secret_value(), "query.ask")
        ] * 3

    async def test_a_task_stops_at_its_step_budget(
        self, orchestrator: Orchestrator, tool_calls: list[tuple[str, str, dict[str, Any]]]
    ) -> None:
        task = envelope("contract.tools", inputs={"calls": 5})  # the budget allows 4
        await orchestrator.submit(task, TOKEN)
        done = await orchestrator.wait(task.task_id, SETTLE_S)
        assert done.status is TaskStatus.FAILED
        assert done.error is not None
        assert "4 of its steps" in done.error
        assert (done.steps, len(tool_calls)) == (4, 4)

    async def test_a_task_stops_at_its_deadline(
        self, orchestrator: Orchestrator, now: datetime
    ) -> None:
        budget = Budget(max_steps=4, max_input_tokens=1000, deadline=now + timedelta(seconds=0.05))
        task = envelope("contract.wait", budget=budget)
        await orchestrator.submit(task, TOKEN)
        done = await orchestrator.wait(task.task_id, SETTLE_S)
        assert (done.status, done.error) == (TaskStatus.FAILED, "the task ran past its deadline")

    async def test_many_tasks_all_finish(self, orchestrator: Orchestrator) -> None:
        tasks = [envelope(inputs={"i": i}) for i in range(12)]
        for task in tasks:
            await orchestrator.submit(task, TOKEN)
        done = await asyncio.gather(*(orchestrator.wait(t.task_id, SETTLE_S) for t in tasks))
        assert [d.status for d in done] == [TaskStatus.SUCCEEDED] * 12
        assert [d.result.output["i"] for d in done if d.result] == list(range(12))
