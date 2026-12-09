"""Ask (P3.11): one question through the whole query plane, as a stream of events.

    guard + router -> retrieval -> IR (L1) or follow-up delta (L0) -> planner
      -> semantic cache? -> compile -> validate (EXPLAIN) -> result cache? -> execute
      -> compose -> caches -> done

Every step is also recorded in the conversation's memory (P3.9), so a session can be replayed
or resumed, and follow-ups build on the last answered turn. The stream is typed events, not
HTTP; ``app/routers/ask.py`` frames them as server-sent events.

L2 (P5.1), when a ``SqlLane`` is given: retrieval -> pruned schema -> SQL written by the
frontier model -> the same validator (scoped to the schema's tables) -> result cache? ->
run on the source as the user -> compose (the same output guard). Without one, L2 closes as
not available.

Events, in the order a full answer streams them: ``session``, ``status`` (before each stage),
``lane``, ``query``, ``cache`` (on a hit), ``result``, ``answer``, ``done``. A stop at any
stage sends ``error`` then ``done``; ``done`` always comes last, with the outcome. Messages in
events are safe to show users: internal reasons go to the log and the trace, not the stream."""

import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Final, Literal, Protocol

from pydantic import Field, JsonValue

from harness.core import (
    AccessDeniedError,
    CompiledQuery,
    ConcurrencyConflictError,
    CoreModel,
    Granularity,
    HarnessError,
    Principal,
    QueryCompiler,
    QueryIR,
    QueryLimitExceededError,
    QueryPlan,
    QueryResult,
    ResultColumn,
    SemanticModel,
    SourceAdapter,
    SourceUnavailableError,
    reset_usage_scope,
    set_usage_scope,
)
from harness.memory import SessionMemory, WorkingSet
from harness.observability import SpanAttr, Tracer
from harness.query.cache import ResultCache, SemanticCache, semantic_version
from harness.query.chart import ChartSpec, ChartType
from harness.query.compose import Answer, AnswerSection, Composer, member_label
from harness.query.execute import Execution, Executor, describe_rows
from harness.query.followup import DeltaGenerator, FollowUpStatus
from harness.query.generate import GenerationStatus, IRGenerator
from harness.query.plan import Planner
from harness.query.retrieval import Retriever
from harness.query.router import PreviousTurn, Route, Router
from harness.query.sqlcheck import SqlScope, SqlValidation, SqlValidator
from harness.query.sqlgen import SqlLane, SqlStatus

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ events


ROUTING_LANE: Final = "routing"
"""The lane a question's LLM calls are spent on before the router has picked one."""


class Stage(StrEnum):
    ROUTE = "route"
    RETRIEVE = "retrieve"
    QUERY = "query"
    PLAN = "plan"
    COMPILE = "compile"
    VALIDATE = "validate"
    EXECUTE = "execute"
    COMPOSE = "compose"
    INVESTIGATE = "investigate"


STATUS: Final = {
    Stage.ROUTE: "Reading the question",
    Stage.RETRIEVE: "Finding the right data",
    Stage.QUERY: "Working out the query",
    Stage.PLAN: "Planning the query",
    Stage.COMPILE: "Preparing the query",
    Stage.VALIDATE: "Checking the query is safe to run",
    Stage.EXECUTE: "Running the query",
    Stage.COMPOSE: "Writing the answer",
    Stage.INVESTIGATE: "Investigating",
}


class Outcome(StrEnum):
    ANSWERED = "answered"
    CLARIFY = "clarify"
    OUT_OF_SCOPE = "out_of_scope"
    REFUSED = "refused"
    NOT_AVAILABLE = "not_available"
    """The lane exists in a later release (L2 raw SQL, L3 analysis)."""
    CANNOT_ANSWER = "cannot_answer"
    FAILED = "failed"


class SessionEvent(CoreModel):
    type: Literal["session"] = "session"
    session_id: str
    turn: int
    resumed: bool


class StatusEvent(CoreModel):
    type: Literal["status"] = "status"
    stage: Stage
    message: str


class LaneEvent(CoreModel):
    type: Literal["lane"] = "lane"
    route: Route
    reason: str
    clarification: str = ""


class QueryEvent(CoreModel):
    type: Literal["query"] = "query"
    ir: QueryIR
    via: Literal["generated", "merged"]
    changes: tuple[str, ...] = ()


class CacheEvent(CoreModel):
    type: Literal["cache"] = "cache"
    kind: Literal["semantic", "result"]
    fetched_at: datetime
    age_s: float


class ResultField(CoreModel):
    """How to show one result column: its label, what it is, how its values read."""

    name: str
    label: str
    role: Literal["dimension", "time", "metric"]
    format: Literal["number", "currency", "percent"] = "number"
    granularity: Granularity | None = None
    """For the time column: the bucket size its values start."""


class ShownQuery(CoreModel):
    """The statement behind the rows, for the "show query" panel. Row-level security is
    applied by the database under the user's role, so the text holds nothing the user may
    not see."""

    source_id: str
    dialect: str
    statement: str


def result_fields(plan: QueryPlan) -> tuple[ResultField, ...]:
    """One field per result column, in ``plan.result_keys()`` order."""
    fields: list[ResultField] = []
    for key in plan.result_keys():
        if key == plan.time_key and plan.window is not None:
            fields.append(
                ResultField(
                    name=key,
                    label=member_label(plan.window.dimension),
                    role="time",
                    granularity=plan.window.granularity,
                )
            )
            continue
        member = plan.members.get(key)
        metric = member is not None and member.kind == "metric"
        fields.append(
            ResultField(
                name=key,
                label=member_label(key, metric=metric),
                role="metric" if metric else "dimension",
                format=member.format if member is not None and metric else "number",
            )
        )
    return tuple(fields)


_NUMERIC: Final = re.compile(r"int|float|decimal|double|real|numeric", re.IGNORECASE)
_KEY_NAME: Final = re.compile(r"(^|_)(id|key|code)$", re.IGNORECASE)


def sql_fields(result: QueryResult) -> tuple[ResultField, ...]:
    """Fields for L2's rows, which have no plan: a numeric column that isn't a key is a
    metric (read as a number), every other column a dimension."""
    return tuple(
        ResultField(
            name=c.name,
            label=c.name.replace("_", " ").strip().capitalize(),
            role="metric"
            if _NUMERIC.search(c.native_type) and not _KEY_NAME.search(c.name)
            else "dimension",
        )
        for c in result.columns
    )


class ResultEvent(CoreModel):
    type: Literal["result"] = "result"
    columns: tuple[ResultColumn, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool
    chart: ChartSpec
    fields: tuple[ResultField, ...] = ()
    query: ShownQuery | None = None


class AnswerEvent(CoreModel):
    type: Literal["answer"] = "answer"
    answer: Answer


class InvestigationEvent(CoreModel):
    """How an L3 investigation went (P9.4): its task, steps, tools and why it stopped."""

    type: Literal["investigation"] = "investigation"
    task_id: str
    steps: int
    partial: bool
    stopped: str | None = None
    tools: tuple[str, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    """The agent's own token use (its children's included), against its budget (P9.8)."""
    failed_tools: tuple[str, ...] = ()
    """Calls that were refused or failed (one entry each), in order."""


AgentStepKind = Literal["started", "plan", "tool", "delegated", "stopped"]


class AgentStepEvent(CoreModel):
    """One step of an L3 investigation as the task board shows it, live (P9.9): the task
    started (with its step budget), a step of the agent's plan, a tool call and its decision,
    a delegation, or why it stopped early. The web app draws these as the progress view."""

    type: Literal["agent_step"] = "agent_step"
    task_id: str
    kind: AgentStepKind
    text: str = ""
    tool: str | None = None
    decision: str | None = None
    """For ``tool``: allowed, denied, held or failed."""
    max_steps: int = 0
    """For ``started``: the task's step budget."""


class InvestigationUpdate(CoreModel):
    """What an investigator reports while it works: it started, a note (a step of its plan, a
    delegation, a stop), a tool call, done."""

    kind: Literal["started", "note", "tool", "finished", "failed"]
    task_id: str
    text: str = ""
    """A note's text; a tool call's tool; for ``finished``, the answer; for ``failed``, why."""
    note_kind: str = "plan"
    """For ``note``: the board note's kind (plan, delegated, stopped)."""
    decision: str | None = None
    """For ``tool``: the gateway's decision."""
    max_steps: int = 0
    """For ``started``: the task's step budget."""
    partial: bool = False
    stopped: str | None = None
    steps: int = 0
    tools: tuple[str, ...] = ()
    skill: str = ""
    """The skill the investigator worked with (``name@version``)."""
    input_tokens: int = 0
    output_tokens: int = 0
    """For ``finished``: the agent's token use over the task (P9.8)."""
    failed_tools: tuple[str, ...] = ()
    """For ``finished``: its calls that were refused or failed (P9.8)."""


STEP_NOTES: Final = frozenset({"plan", "delegated", "stopped"})


def _agent_step(update: InvestigationUpdate) -> AgentStepEvent | None:
    """The progress event for an update, if it is one the progress view shows."""
    if update.kind == "started":
        return AgentStepEvent(task_id=update.task_id, kind="started", max_steps=update.max_steps)
    if update.kind == "tool":
        return AgentStepEvent(
            task_id=update.task_id, kind="tool", tool=update.text, decision=update.decision
        )
    if update.kind == "note" and update.note_kind in STEP_NOTES and update.text.strip():
        kind: AgentStepKind = update.note_kind  # type: ignore[assignment]
        return AgentStepEvent(task_id=update.task_id, kind=kind, text=update.text.strip()[:300])
    return None


class Investigator(Protocol):
    def investigate(
        self, question: str, principal: Principal, session_id: str
    ) -> AsyncIterator[InvestigationUpdate]:
        """Run an investigation of ``question`` for ``principal`` (L3), reporting as it goes;
        the last update is ``finished`` or ``failed``."""
        ...


class ForecastEvent(CoreModel):
    """The published forecast of the series the answer shows over time (P8.8)."""

    type: Literal["forecast"] = "forecast"
    forecast: dict[str, JsonValue]


class ForecastLookup(Protocol):
    async def for_query(self, ir: QueryIR) -> dict[str, JsonValue] | None:
        """The published forecast ``ir`` asks about over time, as a chat block; None when
        it asks about no published series."""
        ...


class ErrorEvent(CoreModel):
    type: Literal["error"] = "error"
    stage: Stage
    code: str
    message: str


class DoneEvent(CoreModel):
    type: Literal["done"] = "done"
    outcome: Outcome
    session_id: str
    turn: int
    elapsed_ms: int
    message: str = ""
    """For outcomes without an answer: what to tell the user."""


AskEvent = Annotated[
    SessionEvent
    | StatusEvent
    | LaneEvent
    | QueryEvent
    | CacheEvent
    | ResultEvent
    | AnswerEvent
    | InvestigationEvent
    | AgentStepEvent
    | ForecastEvent
    | ErrorEvent
    | DoneEvent,
    Field(discriminator="type"),
]


MESSAGES: Final = {
    Outcome.OUT_OF_SCOPE: "I can only answer questions about your company's data.",
    Outcome.NOT_AVAILABLE: {
        Route.L2: (
            "This needs individual records or custom logic beyond the semantic layer; that "
            "kind of question is answered from a later release."
        ),
        Route.L3: (
            "This needs an investigation over several steps (why something changed, what "
            "drives it); that kind of question is answered from a later release."
        ),
    },
}


def safe_message(exc: BaseException, stage: Stage) -> tuple[str, str]:
    """(code, message) to show for a failure; the exception's own text stays in the log."""
    match exc:
        case AccessDeniedError():
            return "access_denied", "You don't have access to the data this question needs."
        case QueryLimitExceededError():
            return "too_slow", "The query took too long. Try a shorter period or fewer groups."
        case SourceUnavailableError():
            return "unavailable", "The data source isn't reachable right now. Try again shortly."
        case ConcurrencyConflictError():
            return (
                "conflict",
                "This conversation changed elsewhere (another tab?). Reload it and ask again.",
            )
        case _:
            return "failed", f"Something went wrong while {STATUS[stage].lower()}."


class _TurnEndedError(Exception):
    """A stage ended the turn on purpose (clarify, refuse, refused by the validator...): the
    events and the memory record are already done; not a failure."""


# ------------------------------------------------------------------ the pipeline


class AskPipeline:
    def __init__(
        self,
        *,
        router: Router,
        retriever: Retriever,
        ir_generator: IRGenerator,
        delta_generator: DeltaGenerator,
        planner: Planner,
        compiler: QueryCompiler | None,
        validator: SqlValidator,
        explain_source: Callable[[str], SourceAdapter],
        executor: Executor | None,
        composer: Composer,
        memory: SessionMemory,
        semantic_cache: SemanticCache,
        result_cache: ResultCache,
        model: Callable[[], Awaitable[SemanticModel]],
        unrestricted_roles: frozenset[str] = frozenset(),
        forecasts: ForecastLookup | None = None,
        investigator: Investigator | None = None,
        sql_lane: SqlLane | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        """``unrestricted_roles``: the database roles that see every row (each source's own
        role). Only principals querying as one of them get a dimension's values listed in
        retrieval: the lists come from whole-table profiles, and a role under row policies
        must not learn values it cannot query."""
        self._unrestricted_roles = unrestricted_roles
        self._forecasts = forecasts
        self._investigator = investigator
        self._sql_lane = sql_lane
        self._router = router
        self._retriever = retriever
        self._ir = ir_generator
        self._delta = delta_generator
        self._planner = planner
        self._compiler = compiler
        self._validator = validator
        self._explain_source = explain_source
        self._executor = executor
        self._composer = composer
        self._memory = memory
        self._semantic_cache = semantic_cache
        self._result_cache = result_cache
        self._model = model
        self._tracer = tracer or Tracer("query")

    async def session(self, principal: Principal, session_id: str | None) -> WorkingSet:
        """The conversation to ask in: loaded (only its owner may) or started. Done before
        streaming, so a wrong owner or an unknown id is a plain HTTP error."""
        if session_id is None:
            return await self._memory.start(principal)
        return await self._memory.load(session_id, principal)

    async def ask(
        self,
        question: str,
        state: WorkingSet,
        principal: Principal,
        *,
        max_age_s: float | None = None,
    ) -> AsyncIterator[AskEvent]:
        started = time.monotonic()
        run = _Run(self, state, principal, max_age_s)
        shown: list[AskEvent] = []
        # the question's LLM calls are spent for its user (the one an agent acts for), on
        # the lane the router picks (P10.5); put back afterwards, so an agent's own calls
        # after a query.ask stay on the agent's lane
        scope = set_usage_scope(
            user=principal.on_behalf_of or principal.subject_id, lane=ROUTING_LANE
        )
        with self._tracer.stage("ask", principal=principal, session_id=state.session_id) as span:
            try:
                async for event in run.go(question):
                    shown.append(event)
                    yield event
            finally:
                span.set_attribute("t2s.ask.outcome", run.outcome.value)
                reset_usage_scope(scope)
                if run.route is not None:
                    span.set_attribute(SpanAttr.LANE, run.route.value)
        done = DoneEvent(
            outcome=run.outcome,
            session_id=run.state.session_id,
            turn=run.turn,
            elapsed_ms=round((time.monotonic() - started) * 1000),
            message=run.message,
        )
        await self._keep(run, [*shown, done])
        yield done

    async def _keep(self, run: _Run, events: list[AskEvent]) -> None:
        """Keep what the user was shown, so the conversation reopens as it was. A turn that
        never opened (the question wasn't recorded) has nothing to keep; failing to keep it
        costs only the replay, never the answer."""
        if run.turn < 1:
            return
        try:
            run.state = await self._memory.record(
                run.state,
                run.principal,
                turn=run.turn,
                events=[e.model_dump(mode="json") for e in events],
            )
        except HarnessError:
            log.exception("keeping the turn's transcript failed")


class _Run:
    """One ask: the state it carries between stages."""

    def __init__(
        self,
        pipeline: AskPipeline,
        state: WorkingSet,
        principal: Principal,
        max_age_s: float | None,
    ) -> None:
        self.p = pipeline
        self.state = state
        self.principal = principal
        self.max_age_s = max_age_s
        self.outcome = Outcome.FAILED
        self.message = ""
        self.turn = 0
        self.route: Route | None = None

    async def go(self, question: str) -> AsyncIterator[AskEvent]:
        stage = Stage.ROUTE
        try:
            resumed = bool(self.state.turns)
            if self.state.open_turn is not None:  # a stream the client left mid-way
                self.state = await self.p._memory.fail(
                    self.state, self.principal, stage="abandoned", reason="interrupted"
                )
            self.state = await self.p._memory.ask(self.state, self.principal, question)
            self.turn = len(self.state.turns)
            yield SessionEvent(session_id=self.state.session_id, turn=self.turn, resumed=resumed)
            async for event in self._answer(question):
                if isinstance(event, StatusEvent):
                    stage = event.stage
                yield event
        except _TurnEndedError:
            pass
        except Exception as exc:  # every failure ends the turn with a safe message
            if not isinstance(exc, HarnessError):
                log.exception("ask failed at %s", stage.value)
            else:
                log.warning("ask failed at %s: %s", stage.value, exc)
            code, message = safe_message(exc, stage)
            self.outcome, self.message = Outcome.FAILED, message
            yield ErrorEvent(stage=stage, code=code, message=message)
            await self._record_failure(stage.value, f"{type(exc).__name__}: {exc}")

    async def _record_failure(self, stage: str, reason: str) -> None:
        if self.state.open_turn is None:
            return
        try:
            self.state = await self.p._memory.fail(
                self.state, self.principal, stage=stage, reason=reason[:500]
            )
        except HarnessError:
            log.exception("recording the failed turn failed")

    async def _close_without_answer(self, outcome: Outcome, message: str, stage: Stage) -> None:
        """End the turn without rows: clarify, refuse, out of scope, not available, cannot
        answer. Recorded as answered (a reply was given) or failed, never as the base."""
        self.outcome, self.message = outcome, message
        if outcome in (Outcome.CLARIFY, Outcome.OUT_OF_SCOPE, Outcome.REFUSED):
            self.state = await self.p._memory.answer(
                self.state,
                self.principal,
                headline=message,
                rows=0,
                truncated=False,
                fallback=False,
                chart="none",
            )
        else:
            await self._record_failure(stage.value, f"{outcome.value}: {message}")
        raise _TurnEndedError

    # ------------------------------------------------------------------ the stages

    async def _answer(self, question: str) -> AsyncIterator[AskEvent]:
        p, me = self.p, self.principal
        sid = self.state.session_id

        yield StatusEvent(stage=Stage.ROUTE, message=STATUS[Stage.ROUTE])
        base = self.state.base
        previous = PreviousTurn(question=base.question, ir=base.ir) if base else None
        decision = await p._router.route(question, previous=previous, principal=me, session_id=sid)
        self.route = decision.route
        set_usage_scope(lane=decision.route.value)
        yield LaneEvent(
            route=decision.route, reason=decision.reason, clarification=decision.clarification
        )
        self.state = await p._memory.decide(self.state, me, decision.route.value, decision.reason)
        match decision.route:
            case Route.REFUSED:
                await self._close_without_answer(Outcome.REFUSED, decision.reason, Stage.ROUTE)
            case Route.OUT_OF_SCOPE:
                await self._close_without_answer(
                    Outcome.OUT_OF_SCOPE, str(MESSAGES[Outcome.OUT_OF_SCOPE]), Stage.ROUTE
                )
            case Route.CLARIFY:
                await self._close_without_answer(
                    Outcome.CLARIFY, decision.clarification, Stage.ROUTE
                )
            case Route.L3 if p._investigator is not None:
                async for event in self._investigate(decision.question):
                    yield event
                return
            case Route.L2 if p._sql_lane is not None:
                async for event in self._raw_sql(decision.question):
                    yield event
                return
            case Route.L2 | Route.L3:
                lanes = MESSAGES[Outcome.NOT_AVAILABLE]
                assert isinstance(lanes, dict)  # noqa: S101 - the table above
                await self._close_without_answer(
                    Outcome.NOT_AVAILABLE, lanes[decision.route], Stage.ROUTE
                )
            case _:
                pass

        model = await p._model()
        yield StatusEvent(stage=Stage.RETRIEVE, message=STATUS[Stage.RETRIEVE])
        follows_up = decision.route is Route.L0 and base is not None and base.ir is not None
        retrieval = await p._retriever.retrieve(
            decision.question,
            model,
            previous=base.ir if follows_up and base is not None else None,
            list_values=me.db_role in p._unrestricted_roles,
            principal=me,
            session_id=sid,
        )

        yield StatusEvent(stage=Stage.QUERY, message=STATUS[Stage.QUERY])
        today = p._planner.today()
        ir: QueryIR | None = None
        via: Literal["generated", "merged"] = "generated"
        changes: tuple[str, ...] = ()
        if decision.route is Route.L0 and base is not None and base.ir is not None:
            follow = await p._delta.generate(
                decision.question,
                base.question,
                base.ir,
                retrieval,
                model,
                today=today,
                principal=me,
                session_id=sid,
            )
            if follow.status is FollowUpStatus.OK and follow.ir is not None:
                ir, via, changes = follow.ir, "merged", follow.changes
            elif follow.status is FollowUpStatus.NEW_QUESTION:
                self.route = Route.L1
                set_usage_scope(lane=Route.L1.value)
                yield LaneEvent(route=Route.L1, reason=follow.reason or "a new question")
                self.state = await p._memory.decide(self.state, me, "L1", follow.reason)
            elif follow.status is FollowUpStatus.CANNOT_ANSWER:
                await self._close_without_answer(
                    Outcome.CANNOT_ANSWER, follow.reason or "No data answers this.", Stage.QUERY
                )
            else:
                raise HarnessError(f"follow-up {follow.status.value}: {follow.reason}")
        if ir is None:
            generated = await p._ir.generate(
                retrieval, model, today=today, previous=previous, principal=me, session_id=sid
            )
            if generated.status is GenerationStatus.CANNOT_ANSWER:
                await self._close_without_answer(
                    Outcome.CANNOT_ANSWER,
                    generated.reason or "No data in the semantic layer answers this.",
                    Stage.QUERY,
                )
            if generated.status is not GenerationStatus.OK or generated.ir is None:
                raise HarnessError(f"IR generation {generated.status.value}: {generated.reason}")
            ir = generated.ir
        yield QueryEvent(ir=ir, via=via, changes=changes)
        self.state = await p._memory.resolve(self.state, me, ir, via=via, changes=changes)

        yield StatusEvent(stage=Stage.PLAN, message=STATUS[Stage.PLAN])
        plan = p._planner.plan(ir, model)
        version = semantic_version(model)
        hit = await p._semantic_cache.get(plan, version, me, max_age_s=self.max_age_s)
        if hit is not None:
            yield CacheEvent(kind="semantic", fetched_at=hit.fetched_at, age_s=hit.age_s)
            shown = ShownQuery(
                source_id=plan.source_id, dialect=plan.source_engine, statement=hit.statement
            )
            for event in self._deliver(plan, hit.execution, hit.answer, shown):
                yield event
            if (forecast := await self._forecast(ir)) is not None:
                yield forecast
            await self._record_answer(hit.execution.result, hit.answer)
            return

        if p._compiler is None or p._executor is None:
            raise SourceUnavailableError("no query compiler is configured")
        yield StatusEvent(stage=Stage.COMPILE, message=STATUS[Stage.COMPILE])
        compiled = await p._compiler.compile(plan, me)

        yield StatusEvent(stage=Stage.VALIDATE, message=STATUS[Stage.VALIDATE])
        validation = await p._validator.validate(
            compiled, plan, model, me, p._explain_source(plan.source_id), session_id=sid
        )
        if not validation.ok:
            refused = self._refusal(validation)
            yield refused
            await self._record_failure(Stage.VALIDATE.value, refused.code.removeprefix("refused:"))
            raise _TurnEndedError

        yield StatusEvent(stage=Stage.EXECUTE, message=STATUS[Stage.EXECUTE])
        cached = await p._result_cache.get(plan, compiled, me, max_age_s=self.max_age_s)
        fetched_at: datetime | None = None
        if cached is not None:
            yield CacheEvent(kind="result", fetched_at=cached.fetched_at, age_s=cached.age_s)
            execution = p._executor.describe(plan, cached.result, principal=me, session_id=sid)
            fetched_at = cached.fetched_at
        else:
            execution = await p._executor.run(plan, validation, me, session_id=sid)
            await p._result_cache.put(plan, compiled, me, execution.result)

        yield StatusEvent(stage=Stage.COMPOSE, message=STATUS[Stage.COMPOSE])
        answer = await p._composer.compose(
            question,
            plan,
            model,
            execution,
            rows_scanned=validation.rows_scanned,
            principal=me,
            session_id=sid,
        )
        await p._semantic_cache.put(
            plan,
            version,
            me,
            execution=execution,
            answer=answer,
            statement=compiled.statement,
            fetched_at=fetched_at,
        )
        shown = ShownQuery(
            source_id=plan.source_id, dialect=plan.source_engine, statement=compiled.statement
        )
        for event in self._deliver(plan, execution, answer, shown):
            yield event
        if (forecast := await self._forecast(ir)) is not None:
            yield forecast
        await self._record_answer(execution.result, answer)

    def _refusal(self, validation: SqlValidation) -> ErrorEvent:
        """The error for a statement the validator refused; ends the turn as failed."""
        codes = ", ".join(sorted({i.code.value for i in validation.issues}))
        log.warning("query refused by the validator (%s): %s", codes, validation.issues)
        message = (
            "This query would read more data than allowed. Try a shorter period or a "
            "narrower question."
            if codes == "too_costly"
            else "The query didn't pass the safety checks, so it wasn't run."
        )
        self.outcome, self.message = Outcome.FAILED, message
        return ErrorEvent(stage=Stage.VALIDATE, code=f"refused:{codes}", message=message)

    async def _raw_sql(self, question: str) -> AsyncIterator[AskEvent]:
        """L2: SQL written for the question over the pruned schema, checked like L1's, run as
        the user and answered under the same output guard."""
        p, me, sid = self.p, self.principal, self.state.session_id
        lane = p._sql_lane
        assert lane is not None  # noqa: S101 - the caller checked
        if p._executor is None:
            raise SourceUnavailableError("no executor is configured")
        model = await p._model()
        yield StatusEvent(stage=Stage.RETRIEVE, message=STATUS[Stage.RETRIEVE])
        retrieval = await p._retriever.retrieve(
            question,
            model,
            list_values=me.db_role in p._unrestricted_roles,
            principal=me,
            session_id=sid,
        )
        schema = await lane.schema(retrieval, model)
        if schema is None:
            await self._close_without_answer(
                Outcome.CANNOT_ANSWER, "No table I can read answers this.", Stage.RETRIEVE
            )
            return

        yield StatusEvent(stage=Stage.QUERY, message=STATUS[Stage.QUERY])
        today = p._planner.today()
        source = p._explain_source(schema.source_id)
        scope = SqlScope(
            source_id=schema.source_id,
            engine=schema.engine,
            allowed=schema.allowed,
            max_limit=lane.max_rows,
        )

        async def check(sql: str) -> SqlValidation:
            compiled = CompiledQuery(engine=schema.engine, statement=sql)
            return await p._validator.validate_scope(compiled, scope, me, source, session_id=sid)

        written = await lane.write(
            question, schema, today=today, check=check, principal=me, session_id=sid
        )
        generated = written.generation
        if generated.status is SqlStatus.CANNOT_ANSWER:
            await self._close_without_answer(
                Outcome.CANNOT_ANSWER,
                generated.reason or "No table I can read answers this.",
                Stage.QUERY,
            )
        if generated.status is SqlStatus.UNSUPPORTED:
            lanes = MESSAGES[Outcome.NOT_AVAILABLE]
            assert isinstance(lanes, dict)  # noqa: S101 - the table above
            await self._close_without_answer(Outcome.NOT_AVAILABLE, lanes[Route.L2], Stage.QUERY)
        if generated.status is not SqlStatus.OK:
            raise HarnessError(f"SQL generation {generated.status.value}: {generated.reason}")
        compiled = CompiledQuery(engine=schema.engine, statement=written.sql)
        shown = ShownQuery(
            source_id=schema.source_id, dialect=schema.engine, statement=compiled.statement
        )

        # the checks ran with each attempt above; this marks the stage for the stream
        yield StatusEvent(stage=Stage.VALIDATE, message=STATUS[Stage.VALIDATE])
        validation = written.validation
        assert validation is not None  # noqa: S101 - set whenever the model wrote SQL
        if not validation.ok:
            refused = self._refusal(validation)
            yield refused
            codes = refused.code.removeprefix("refused:")
            await self._record_failure(Stage.VALIDATE.value, f"{codes}; SQL: {compiled.statement}")
            raise _TurnEndedError

        yield StatusEvent(stage=Stage.EXECUTE, message=STATUS[Stage.EXECUTE])
        key = ResultCache.statement_key(schema.source_id, compiled, me, lane.max_rows)
        cached = await p._result_cache.get_key(key, max_age_s=self.max_age_s)
        if cached is not None:
            yield CacheEvent(kind="result", fetched_at=cached.fetched_at, age_s=cached.age_s)
            execution = describe_rows(cached.result)
        else:
            execution = await p._executor.run_sql(
                source,
                compiled,
                validation,
                me,
                max_rows=lane.max_rows,
                timeout_s=lane.timeout_s,
                session_id=sid,
            )
            await p._result_cache.put_key(key, execution.result)

        yield StatusEvent(stage=Stage.COMPOSE, message=STATUS[Stage.COMPOSE])
        answer = await p._composer.compose_rows(
            question,
            execution,
            today=today,
            source_id=schema.source_id,
            tables=[t.name for t in schema.tables],
            skill=generated.skill,
            repairs=written.repairs,
            fixes=written.fixes,
            rows_scanned=validation.rows_scanned,
            principal=me,
            session_id=sid,
        )
        result = execution.result
        yield ResultEvent(
            columns=result.columns,
            rows=result.rows,
            truncated=result.truncated,
            chart=execution.chart,
            fields=sql_fields(result),
            query=shown,
        )
        yield AnswerEvent(answer=answer)
        await self._record_answer(result, answer)

    async def _investigate(self, question: str) -> AsyncIterator[AskEvent]:
        """L3: the question goes to the investigator (the Analyst agent); its plan streams as
        status, its answer comes back as the turn's answer, partial when it was stopped."""
        investigator = self.p._investigator
        assert investigator is not None  # noqa: S101 - the caller checked
        yield StatusEvent(stage=Stage.INVESTIGATE, message=STATUS[Stage.INVESTIGATE])
        last: InvestigationUpdate | None = None
        async for update in investigator.investigate(
            question, self.principal, self.state.session_id
        ):
            last = update
            step = _agent_step(update)
            if step is not None:
                yield step
            if update.kind == "note" and update.note_kind == "plan" and update.text.strip():
                yield StatusEvent(stage=Stage.INVESTIGATE, message=update.text.strip()[:300])
        if last is None or last.kind != "finished" or not last.text.strip():
            reason = last.text if last is not None and last.text else "it didn't finish"
            raise HarnessError(f"the investigation failed: {reason}")
        text = last.text.strip()
        headline = text.split("\n", 1)[0].strip()
        if len(headline) > 240:
            headline = headline[:237].rstrip() + "…"
        caveats = (
            (
                f"The investigation stopped before it finished ({last.stopped}); this is what it "
                "found so far.",
            )
            if last.partial
            else ()
        )
        answer = Answer(
            headline=headline,
            sections=(
                AnswerSection(title="Investigation", body=text),
                *(
                    (AnswerSection(title="Caveats", body="\n".join(f"- {c}" for c in caveats)),)
                    if caveats
                    else ()
                ),
            ),
            caveats=caveats,
            chart=ChartSpec(type=ChartType.TABLE, reason="an investigation has no single result"),
            skill=last.skill or "investigation",
        )
        yield InvestigationEvent(
            task_id=last.task_id,
            steps=last.steps,
            partial=last.partial,
            stopped=last.stopped,
            tools=last.tools,
            input_tokens=last.input_tokens,
            output_tokens=last.output_tokens,
            failed_tools=last.failed_tools,
        )
        yield AnswerEvent(answer=answer)
        self.state = await self.p._memory.answer(
            self.state,
            self.principal,
            headline=headline,
            rows=0,
            truncated=False,
            fallback=False,
            chart="none",
        )
        self.outcome = Outcome.ANSWERED

    async def _forecast(self, ir: QueryIR) -> ForecastEvent | None:
        """The answer's published forecast; a lookup that fails leaves the answer as it is."""
        if self.p._forecasts is None:
            return None
        try:
            block = await self.p._forecasts.for_query(ir)
        except Exception:
            log.warning("forecast lookup failed for %s", ir.metrics, exc_info=True)
            return None
        return ForecastEvent(forecast=block) if block is not None else None

    def _deliver(
        self, plan: QueryPlan, execution: Execution, answer: Answer, shown: ShownQuery
    ) -> list[AskEvent]:
        result = execution.result
        return [
            ResultEvent(
                columns=result.columns,
                rows=result.rows,
                truncated=result.truncated,
                chart=execution.chart,
                fields=result_fields(plan),
                query=shown,
            ),
            AnswerEvent(answer=answer),
        ]

    async def _record_answer(self, result: QueryResult, answer: Answer) -> None:
        self.state = await self.p._memory.answer(
            self.state,
            self.principal,
            headline=answer.headline,
            rows=len(result.rows),
            truncated=result.truncated,
            fallback=answer.fallback,
            chart=answer.chart.type.value,
        )
        self.outcome = Outcome.ANSWERED
