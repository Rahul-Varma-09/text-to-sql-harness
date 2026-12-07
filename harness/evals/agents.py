"""Agent evals (P9.8): golden cases for the agents (the Analyst on the L3 lane, the Growth
Advisor, the Metadata Steward), checked on their trajectories and their cost per answer.

**A case** names the agent, the task (a "why" question for the Analyst, asked in chat as a user
would; a focus for the others), the roles of the person asking, and what a good run does:
``expect`` lists the tools it must call (in that order, others may come between), the tools it
must not call, how it must end (answered, partial, or either), the route (L3 for the Analyst),
words the answer must mention, the fewest suggestions or proposals, and whether the catalog
must be left as it was. Every run is also held to its **budget**: never more turns than its
steps (plus the one wrap-up after a stop), never more tokens than its input and output budgets.

**Recordings.** An agent's prompts carry ids that change on every run (sessions, tasks), so a
request-keyed cassette never replays. A recording instead keeps **every model call of the run,
by purpose, in order**: the agent's own turns with the tool whose result each one answers
(``after``), and the calls the tools make on the way (the router, the query writer, the
composer behind ``query.ask``). Replay serves them back turn by turn and fails the case as soon
as the agent goes elsewhere (``TrajectoryMismatchError``); tool results come from the stack, as
they do live. Each call keeps its model and token counts, so a replay reports what the run cost
when it was recorded.

**Modes.** ``live``: the real model; ``record``: the same, saving one recording per case;
``replay``: the recordings, free. Live and record stop before a case that would start past the
cost cap. The application layer supplies how a case is asked (``Ask``) and the model per case.
"""

import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final, Literal, NamedTuple, Self

import yaml
from pydantic import Field, NonNegativeInt, PositiveInt, ValidationError, model_validator

from harness.core import (
    Clock,
    CoreModel,
    HarnessError,
    LlmClient,
    LlmRequest,
    LlmResponse,
    LlmUsage,
    Role,
    UsageRecord,
    UsageSink,
)
from harness.observability import UsageCostRecorder

log = logging.getLogger(__name__)

AgentName = Literal["analyst", "growth_advisor", "metadata_steward"]
AgentMode = Literal["replay", "record", "live"]
AGENT_PURPOSE_PREFIX: Final = "agent_"
"""Agents' LLM purposes (``agent_<name>``): their calls are turns, matched by ``after``."""
STOP: Final = "<stop>"
RETRY: Final = "<retry>"
"""``after`` for a turn that answers "that wasn't a usable action"."""


def kind_of(agent: AgentName) -> str:
    return f"agent.{agent}"


def purpose_of(agent: AgentName) -> str:
    return f"{AGENT_PURPOSE_PREFIX}{agent}"


# ------------------------------------------------------------------ the golden agent set


class AgentSetError(HarnessError):
    """An agent golden set or a recording is missing or malformed."""


class AgentExpect(CoreModel):
    status: Literal["answered", "partial", "any"] = "answered"
    lane: str | None = None
    """The route the question must take (``L3`` for the Analyst)."""
    must_call: tuple[str, ...] = ()
    """Tools it calls, in this order; other calls may come between."""
    must_not_call: tuple[str, ...] = ()
    tools_fail: NonNegativeInt = 0
    """Tool calls that may be refused or fail (a good run's calls go through)."""
    max_steps: PositiveInt | None = None
    """Fewer turns than its budget allows: a good run doesn't need them all."""
    mentions: tuple[str, ...] = ()
    """Words or numbers the answer must contain (case ignored)."""
    min_items: NonNegativeInt = 0
    """Suggestions (Growth Advisor) or proposals (Metadata Steward) at least."""
    changes_nothing: bool = False
    """The catalog's artifacts must be exactly as they were."""


class AgentCase(CoreModel):
    id: str = Field(pattern=r"^ag-\d{3}$")
    agent: AgentName
    task: str = Field(min_length=1)
    """The Analyst: the question asked in chat. The others: what to focus on."""
    roles: tuple[Role, ...] = Field(min_length=1)
    """The roles of the person the agent works for."""
    domain: str | None = None
    """The Growth Advisor: only this domain's opportunities."""
    kind: str | None = None
    """The Metadata Steward: only this kind of leftover."""
    tags: tuple[str, ...] = ()
    expect: AgentExpect = AgentExpect()
    note: str = ""

    @model_validator(mode="after")
    def _fits_the_agent(self) -> Self:
        if self.domain is not None and self.agent != "growth_advisor":
            raise ValueError("only a Growth Advisor case has a domain")
        if self.kind is not None and self.agent != "metadata_steward":
            raise ValueError("only a Metadata Steward case has a kind")
        if self.expect.min_items and self.agent == "analyst":
            raise ValueError("min_items counts suggestions or proposals: not for the Analyst")
        return self


class AgentSet(CoreModel):
    name: str
    source_id: str
    today: date
    """Relative periods ("last month") count back from this date."""
    timezone: str
    cases: tuple[AgentCase, ...]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [c.id for c in self.cases]
        if twice := sorted({i for i in ids if ids.count(i) > 1}):
            raise ValueError(f"case ids used twice: {', '.join(twice)}")
        return self

    def sample(self, size: int | None) -> AgentSet:
        """``size`` cases spread across the set, every agent first: the first case of each
        agent, then every n-th of the rest (deterministic)."""
        if size is None or size >= len(self.cases):
            return self
        firsts = {c.agent: c for c in reversed(self.cases)}
        picked = [c for c in self.cases if firsts[c.agent] is c][:size]
        rest = [c for c in self.cases if c not in picked]
        need = size - len(picked)
        if need > 0 and rest:
            step = len(rest) / need
            picked += [rest[int(i * step)] for i in range(min(need, len(rest)))]
        order = {c.id: i for i, c in enumerate(self.cases)}
        return self.model_copy(update={"cases": tuple(sorted(picked, key=lambda c: order[c.id]))})

    def only(self, ids: Sequence[str]) -> AgentSet:
        unknown = sorted(set(ids) - {c.id for c in self.cases})
        if unknown:
            raise AgentSetError(f"no case {', '.join(unknown)} in {self.name}")
        return self.model_copy(update={"cases": tuple(c for c in self.cases if c.id in ids)})


def _problems(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:10])


def load_agent_set(path: Path) -> AgentSet:
    if not path.is_file():
        raise AgentSetError(f"no agent golden set at {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise AgentSetError(f"{path}: not valid YAML: {exc}") from exc
    try:
        return AgentSet.model_validate(data)
    except ValidationError as exc:
        raise AgentSetError(f"{path}: {_problems(exc)}") from exc


# ------------------------------------------------------------------ recordings


class RecordedCall(CoreModel):
    purpose: str
    after: str | None = None
    """An agent turn: the tool whose result it answers, ``<stop>`` for the wrap-up after a
    stop, ``<retry>`` after an unusable answer, None for the first turn. Other calls: None."""
    text: str
    model: str
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    stop_reason: str = "end_turn"


class Recording(CoreModel):
    case_id: str
    agent: AgentName
    recorded: str
    """``live <date>``, or ``hand-written`` until a live run replaces it."""
    task: str
    calls: tuple[RecordedCall, ...]

    @classmethod
    def load(cls, path: Path) -> Recording:
        try:
            return cls.model_validate_json(path.read_text(encoding="utf-8"))
        except ValidationError as exc:
            raise AgentSetError(f"{path}: {_problems(exc)}") from exc

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(self.model_dump(mode="json"), indent=2, ensure_ascii=False)
        path.write_text(body + "\n", encoding="utf-8")


def recording_path(directory: Path, case_id: str) -> Path:
    return directory / f"{case_id}.json"


def after_of(request: LlmRequest) -> str | None:
    """What an agent turn answers, read from its last message (see ``harness.orchestration``):
    the task, the stop request, a tool's result, or a refused answer."""
    if not request.messages:
        return None
    last = request.messages[-1].content
    if last.startswith("Your task:"):
        return None
    if last.startswith("You must stop now"):
        return STOP
    if last.startswith("Result of "):
        return last.removeprefix("Result of ").split(":", 1)[0]
    return RETRY


def _is_agent(purpose: str) -> bool:
    return purpose.startswith(AGENT_PURPOSE_PREFIX)


class TrajectoryMismatchError(AssertionError):
    """The run didn't do what the recording did (not a ``HarnessError``: the agent runtime
    must not take it for a model failure and carry on)."""


class ReplayClient:
    """Serves a recording back: each purpose's calls in order; an agent turn only when the
    request shows the agent got where the recording did. Usage is reported as recorded, so a
    replay costs nothing but says what the run cost live."""

    def __init__(self, recording: Recording, usage: UsageSink, clock: Clock) -> None:
        self.recording = recording
        self._usage = usage
        self._clock = clock
        self._queues: dict[str, deque[RecordedCall]] = {}
        for call in recording.calls:
            self._queues.setdefault(call.purpose, deque()).append(call)
        self.problems: list[str] = []

    @property
    def unserved(self) -> int:
        return sum(len(q) for q in self._queues.values())

    def _miss(self, message: str) -> TrajectoryMismatchError:
        self.problems.append(message)
        return TrajectoryMismatchError(message)

    async def complete(self, request: LlmRequest) -> LlmResponse:
        queue = self._queues.get(request.purpose)
        if not queue:
            raise self._miss(f"an unrecorded {request.purpose} call")
        call = queue[0]
        if _is_agent(request.purpose):
            got = after_of(request)
            if got != call.after:
                want = "the task" if call.after is None else call.after
                seen = "the task" if got is None else got
                raise self._miss(
                    f"{request.purpose}: the recording answers {want}, the run reached {seen}"
                )
        queue.popleft()
        self._usage.record(
            UsageRecord(
                purpose=request.purpose,
                tier=request.tier,
                model=call.model,
                source="replay",
                input_tokens=call.input_tokens,
                output_tokens=call.output_tokens,
                cache_read_tokens=0,
                cache_write_tokens=0,
                latency_ms=0,
                stop_reason=call.stop_reason,
                recorded_at=self._clock.now(),
            )
        )
        return LlmResponse(
            text=call.text,
            model=call.model,
            usage=LlmUsage(input_tokens=call.input_tokens, output_tokens=call.output_tokens),
            stop_reason=call.stop_reason,
        )


class RecordingClient:
    """Calls ``inner`` (the live model) and keeps every call for the case's recording."""

    def __init__(self, inner: LlmClient) -> None:
        self._inner = inner
        self.calls: list[RecordedCall] = []

    async def complete(self, request: LlmRequest) -> LlmResponse:
        response = await self._inner.complete(request)
        self.calls.append(
            RecordedCall(
                purpose=request.purpose,
                after=after_of(request) if _is_agent(request.purpose) else None,
                text=response.text,
                model=response.model,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                stop_reason=response.stop_reason,
            )
        )
        return response


class SwitchingLlm:
    """The container's model: whatever client the current case uses."""

    def __init__(self, current: LlmClient) -> None:
        self.current = current

    async def complete(self, request: LlmRequest) -> LlmResponse:
        return await self.current.complete(request)


# ------------------------------------------------------------------ asking and checking


class AgentAnswer(CoreModel):
    """How a case's run ended, as its entry point reports it."""

    status: Literal["answered", "partial", "failed"]
    task_id: str | None = None
    lane: str | None = None
    steps: int = 0
    tools: tuple[str, ...] = ()
    failed_tools: tuple[str, ...] = ()
    """Calls the gateway refused or that failed."""
    stopped: str | None = None
    answer: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    """The agent's own (with its children's), against its budget."""
    items: int | None = None
    """Suggestions or proposals in the answer (None: not counted for this agent)."""
    problem: str | None = None
    """The answer doesn't hold for its agent (its finish check), or why the run failed."""


class AgentBudget(CoreModel):
    max_steps: PositiveInt
    max_input_tokens: PositiveInt
    max_output_tokens: PositiveInt


class Check(CoreModel):
    name: str
    ok: bool
    detail: str = ""


def _in_order(called: Sequence[str], wanted: Sequence[str]) -> bool:
    it = iter(called)
    return all(any(c == w for c in it) for w in wanted)


def check_run(
    case: AgentCase, answer: AgentAnswer, budget: AgentBudget, *, unchanged: bool | None
) -> tuple[Check, ...]:
    """Every check the case asks for, and the budget's, on how its run went."""
    e = case.expect
    checks = [
        Check(
            name="status",
            ok=answer.status != "failed" and e.status in ("any", answer.status),
            detail=f"{answer.status}" + (f": {answer.problem}" if answer.problem else ""),
        )
    ]
    if e.lane is not None:
        checks.append(Check(name="lane", ok=answer.lane == e.lane, detail=str(answer.lane)))
    tools = " > ".join(answer.tools) or "none"
    if e.must_call:
        ok = _in_order(answer.tools, e.must_call)
        checks.append(Check(name="must_call", ok=ok, detail=tools))
    if e.must_not_call:
        bad = sorted(set(e.must_not_call) & set(answer.tools))
        checks.append(Check(name="must_not_call", ok=not bad, detail=", ".join(bad)))
    failed = answer.failed_tools
    checks.append(Check(name="tools_ok", ok=len(failed) <= e.tools_fail, detail=", ".join(failed)))
    wrap_up = 1 if answer.stopped else 0
    steps_cap = min(e.max_steps or budget.max_steps, budget.max_steps) + wrap_up
    checks.append(
        Check(name="steps", ok=answer.steps <= steps_cap, detail=f"{answer.steps} of {steps_cap}")
    )
    checks.append(
        Check(
            name="tokens",
            ok=answer.input_tokens <= budget.max_input_tokens
            and answer.output_tokens <= budget.max_output_tokens,
            detail=f"in {answer.input_tokens}/{budget.max_input_tokens}, "
            f"out {answer.output_tokens}/{budget.max_output_tokens}",
        )
    )
    if case.agent != "analyst":
        checks.append(
            Check(name="answer_holds", ok=answer.problem is None, detail=answer.problem or "")
        )
    if e.mentions:
        text = answer.answer.lower()
        missing = [m for m in e.mentions if m.lower() not in text]
        checks.append(Check(name="mentions", ok=not missing, detail=", ".join(missing)))
    if e.min_items:
        got = answer.items or 0
        checks.append(Check(name="min_items", ok=got >= e.min_items, detail=f"{got}"))
    if e.changes_nothing:
        checks.append(Check(name="changes_nothing", ok=unchanged is True, detail=""))
    return tuple(checks)


# ------------------------------------------------------------------ the runner


class AgentCaseResult(CoreModel):
    id: str
    agent: AgentName
    task: str
    tags: tuple[str, ...]
    status: str | None = None
    lane: str | None = None
    steps: int = 0
    tools: tuple[str, ...] = ()
    stopped: str | None = None
    answer: str = ""
    checks: tuple[Check, ...] = ()
    passed: bool = False
    within_budget: bool = True
    reason: str = ""
    """The failed checks (or why it was skipped)."""
    skipped: bool = False
    recorded: str | None = None
    """For a replay: when (or how) the recording was made."""
    agent_input_tokens: int = 0
    agent_output_tokens: int = 0
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    """Every model call of the case: the agent's turns and its tools' calls."""
    cost: Decimal = Decimal(0)
    """What the case costs at list price, live (a replay reports the recorded run's)."""
    billed: Decimal = Decimal(0)
    """What this run paid (live and record only)."""
    latency_ms: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class AgentEvalRun(CoreModel):
    set_name: str
    mode: AgentMode
    started_at: datetime
    finished_at: datetime
    cases: tuple[AgentCaseResult, ...]
    stopped_for_budget: bool = False
    max_cost: Decimal | None = None


Ask = Callable[[AgentCase], Awaitable[AgentAnswer]]
Snapshot = Callable[[], Awaitable[object]]


class _Spend(NamedTuple):
    calls: int
    input_tokens: int
    output_tokens: int
    listed: Decimal
    billed: Decimal

    def since(self, earlier: _Spend) -> _Spend:
        return _Spend(
            self.calls - earlier.calls,
            self.input_tokens - earlier.input_tokens,
            self.output_tokens - earlier.output_tokens,
            self.listed - earlier.listed,
            self.billed - earlier.billed,
        )


def _spend(recorder: UsageCostRecorder) -> _Spend:
    totals = recorder.totals()
    return _Spend(
        sum(t.calls for t in totals),
        sum(t.input_tokens for t in totals),
        sum(t.output_tokens for t in totals),
        sum((t.list_cost for t in totals), Decimal(0)),
        sum((t.billed_cost for t in totals), Decimal(0)),
    )


class AgentEvalRunner:
    def __init__(
        self,
        ask: Ask,
        llm: SwitchingLlm,
        live: LlmClient,
        usage: UsageCostRecorder,
        clock: Clock,
        *,
        budgets: Mapping[AgentName, AgentBudget],
        recordings: Path,
        snapshot: Snapshot,
        max_cost: Decimal | None = None,
    ) -> None:
        """``live``: the real model (record and live mode); ``recordings``: one file per case;
        ``snapshot``: the catalog's artifacts as they are, for ``changes_nothing``."""
        self._ask = ask
        self._llm = llm
        self._live = live
        self._usage = usage
        self._clock = clock
        self._budgets = budgets
        self._recordings = recordings
        self._snapshot = snapshot
        self._max_cost = max_cost

    async def run(
        self,
        cases: AgentSet,
        mode: AgentMode,
        *,
        progress: Callable[[AgentCaseResult], None] | None = None,
    ) -> AgentEvalRun:
        started = self._clock.now()
        capped = self._max_cost if mode != "replay" else None
        spent = Decimal(0)
        stopped = False
        results: list[AgentCaseResult] = []
        for case in cases.cases:
            if capped is not None and spent >= capped:
                stopped = True
                results.append(self._skipped(case, f"budget of {capped} reached"))
                continue
            result = await self._case(case, mode)
            spent += result.billed
            results.append(result)
            if progress is not None:
                progress(result)
        return AgentEvalRun(
            set_name=cases.name,
            mode=mode,
            started_at=started,
            finished_at=self._clock.now(),
            cases=tuple(results),
            stopped_for_budget=stopped,
            max_cost=capped,
        )

    @staticmethod
    def _skipped(case: AgentCase, reason: str) -> AgentCaseResult:
        return AgentCaseResult(
            id=case.id,
            agent=case.agent,
            task=case.task,
            tags=case.tags,
            reason=reason,
            skipped=True,
        )

    async def _case(self, case: AgentCase, mode: AgentMode) -> AgentCaseResult:
        path = recording_path(self._recordings, case.id)
        replay: ReplayClient | None = None
        recorder: RecordingClient | None = None
        if mode == "replay":
            if not path.is_file():
                return self._skipped(case, f"not recorded ({path})")
            recording = Recording.load(path)
            if recording.task != case.task or recording.agent != case.agent:
                return self._skipped(case, "the case changed since it was recorded")
            replay = ReplayClient(recording, self._usage, self._clock)
            self._llm.current = replay
        elif mode == "record":
            recorder = RecordingClient(self._live)
            self._llm.current = recorder
        else:
            self._llm.current = self._live
        before_usage = _spend(self._usage)
        before = await self._snapshot() if case.expect.changes_nothing else None
        started = time.monotonic()
        try:
            answer = await self._ask(case)
        except Exception as exc:  # a broken case must not stop the run
            log.exception("agent eval case %s crashed", case.id)
            answer = AgentAnswer(status="failed", problem=f"crashed: {type(exc).__name__}: {exc}")
        latency = round((time.monotonic() - started) * 1000)
        unchanged = (await self._snapshot() == before) if case.expect.changes_nothing else None
        spent = _spend(self._usage).since(before_usage)
        checks = list(check_run(case, answer, self._budgets[case.agent], unchanged=unchanged))
        if replay is not None:
            ok = not replay.problems and replay.unserved == 0
            detail = "; ".join(replay.problems) or (
                f"{replay.unserved} recorded calls never asked for" if replay.unserved else ""
            )
            checks.append(Check(name="replay", ok=ok, detail=detail))
        if recorder is not None:
            Recording(
                case_id=case.id,
                agent=case.agent,
                recorded=f"live {self._clock.now().date().isoformat()}",
                task=case.task,
                calls=tuple(recorder.calls),
            ).save(path)
        failed = [c for c in checks if not c.ok]
        return AgentCaseResult(
            id=case.id,
            agent=case.agent,
            task=case.task,
            tags=case.tags,
            status=answer.status,
            lane=answer.lane,
            steps=answer.steps,
            tools=answer.tools,
            stopped=answer.stopped,
            answer=answer.answer,
            checks=tuple(checks),
            passed=not failed,
            within_budget=all(c.ok for c in checks if c.name in ("steps", "tokens")),
            reason="; ".join(f"{c.name}: {c.detail}" if c.detail else c.name for c in failed),
            recorded=replay.recording.recorded if replay is not None else None,
            agent_input_tokens=answer.input_tokens,
            agent_output_tokens=answer.output_tokens,
            llm_calls=spent.calls,
            input_tokens=spent.input_tokens,
            output_tokens=spent.output_tokens,
            cost=spent.listed,
            billed=spent.billed,
            latency_ms=latency,
        )
