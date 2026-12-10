"""The eval runner (P3.12): a golden set through the ask pipeline, scored case by case.

Each case starts a new conversation (earlier turns of a follow-up are asked first, in the same
conversation) and asks its question with the caches off (``max_age_s=0``), so every answer is
computed and its cost is real. The runner reads the outcome, the lane and the rows from the
event stream; the case's tokens, model calls and cost are the difference in the usage totals
across its question; the reference query runs on the source as the harness's own role.

A case is **correct** when the turn ends with the expected outcome and, for an answered case,
its rows equal the reference rows. The lane is scored on its own (a follow-up answered as a
new question can still be correct). In ``live`` and ``record`` mode the run stops before the
case that would start past ``EVAL_MAX_COST``; the rest are marked skipped."""

import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Literal

from harness.core import Clock, CoreModel, Principal
from harness.evals.golden import GoldenCase, GoldenSet
from harness.evals.score import compare_rows
from harness.evals.skills import SkillScore
from harness.observability import UsageCostRecorder
from harness.query import (
    AnswerEvent,
    AskPipeline,
    DoneEvent,
    ErrorEvent,
    LaneEvent,
    Outcome,
    ResultEvent,
)

log = logging.getLogger(__name__)

Mode = Literal["oracle", "replay", "record", "live"]
Reference = Callable[[str], Awaitable[Sequence[Sequence[object]]]]


class CaseResult(CoreModel):
    id: str
    question: str
    tags: tuple[str, ...]
    expected: Outcome
    outcome: Outcome | None = None
    expected_lane: str
    lane: str | None = None
    correct: bool = False
    lane_correct: bool = False
    reason: str = ""
    """Why it isn't correct (or why it was skipped)."""
    rows: int | None = None
    fallback: bool | None = None
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Decimal = Decimal(0)
    latency_ms: int = 0
    skipped: bool = False
    purposes: tuple[str, ...] = ()
    """The pipeline stages that called the model while answering (``ir_generation``,
    ``ir_delta``...): which skills the case measured."""

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


UNREACHABLE_STREAK: Final = 3
"""Cases in a row without one successful model call that stop a live or record run."""


class EvalRun(CoreModel):
    set_name: str
    engine: str
    mode: Mode
    started_at: datetime
    finished_at: datetime
    cases: tuple[CaseResult, ...]
    stopped_for_budget: bool = False
    max_cost: Decimal | None = None
    stopped_unreachable: bool = False
    """The model stopped answering (connection or API errors) and the rest were skipped: the
    run measures nothing and must not be kept as a recording."""
    sampled: bool = False
    """Only part of the set ran (``--sample``, ``--smoke``): too few cases to score skills."""
    skills: tuple[SkillScore, ...] = ()
    """Each skill version the run used, scored on the cases that called it."""


def _calls(recorder: UsageCostRecorder) -> Counter[str]:
    calls: Counter[str] = Counter()
    for total in recorder.totals():
        calls[total.purpose] += total.calls
    return calls


def _usage(recorder: UsageCostRecorder) -> tuple[int, int, int, Decimal]:
    calls = input_tokens = output_tokens = 0
    cost = Decimal(0)
    for total in recorder.totals():
        calls += total.calls
        input_tokens += total.input_tokens
        output_tokens += total.output_tokens
        cost += total.billed_cost
    return calls, input_tokens, output_tokens, cost


class EvalRunner:
    def __init__(
        self,
        pipeline: Callable[[], AskPipeline],
        usage: UsageCostRecorder,
        reference: Reference,
        principal: Principal,
        clock: Clock,
        *,
        max_cost: Decimal | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._usage = usage
        self._reference = reference
        self._principal = principal
        self._clock = clock
        self._max_cost = max_cost

    async def run(
        self,
        golden: GoldenSet,
        mode: Mode,
        *,
        progress: Callable[[CaseResult], None] | None = None,
    ) -> EvalRun:
        started = self._clock.now()
        results: list[CaseResult] = []
        spent = Decimal(0)
        stopped = unreachable = False
        streak = 0
        live = mode in ("live", "record")
        capped = self._max_cost if live else None
        for case in golden.cases:
            if unreachable:
                results.append(self._skipped(case, "the model stopped answering"))
                continue
            if capped is not None and spent >= capped:
                stopped = True
                results.append(self._skipped(case, f"budget of {capped} reached"))
                continue
            result = await self._case(case)
            spent += result.cost
            results.append(result)
            if progress is not None:
                progress(result)
            # every question makes at least one model call (the router); none succeeding,
            # several times running, means the model is unreachable, not wrong
            streak = streak + 1 if live and result.llm_calls == 0 and not result.correct else 0
            unreachable = streak >= UNREACHABLE_STREAK
        return EvalRun(
            set_name=golden.name,
            engine=golden.engine,
            mode=mode,
            started_at=started,
            finished_at=self._clock.now(),
            cases=tuple(results),
            stopped_for_budget=stopped,
            max_cost=capped,
            stopped_unreachable=unreachable,
        )

    @staticmethod
    def _skipped(case: GoldenCase, reason: str) -> CaseResult:
        return CaseResult(
            id=case.id,
            question=case.question,
            tags=case.tags,
            expected=case.expected,
            expected_lane=case.lane.value,
            reason=reason,
            skipped=True,
        )

    async def _ask(self, pipeline: AskPipeline, state: Any, question: str) -> list[Any]:
        return [
            event async for event in pipeline.ask(question, state, self._principal, max_age_s=0)
        ]

    async def _case(self, case: GoldenCase) -> CaseResult:
        result = self._skipped(case, "").model_copy(update={"skipped": False})
        pipeline = self._pipeline()
        try:
            state = await pipeline.session(self._principal, None)
            for turn in case.before:
                events = await self._ask(pipeline, state, turn.question)
                done = events[-1]
                if not isinstance(done, DoneEvent) or done.outcome is not Outcome.ANSWERED:
                    return result.model_copy(
                        update={"reason": f"earlier turn {turn.question!r} wasn't answered"}
                    )
                state = await pipeline.session(self._principal, done.session_id)
            calls, tokens_in, tokens_out, cost = _usage(self._usage)
            by_purpose = _calls(self._usage)
            started = time.monotonic()
            events = await self._ask(pipeline, state, case.question)
            latency = round((time.monotonic() - started) * 1000)
            calls2, tokens_in2, tokens_out2, cost2 = _usage(self._usage)
            purposes = tuple(sorted(+(_calls(self._usage) - by_purpose)))
        except Exception as exc:  # a broken case must not stop the run
            log.exception("eval case %s crashed", case.id)
            return result.model_copy(update={"reason": f"crashed: {type(exc).__name__}: {exc}"})

        lanes = [e.route.value for e in events if isinstance(e, LaneEvent)]
        done = events[-1]
        assert isinstance(done, DoneEvent)  # noqa: S101 - the pipeline always ends with done
        rows = next((e.rows for e in events if isinstance(e, ResultEvent)), None)
        answer = next((e.answer for e in events if isinstance(e, AnswerEvent)), None)
        error = next((e for e in events if isinstance(e, ErrorEvent)), None)
        result = result.model_copy(
            update={
                "outcome": done.outcome,
                "lane": lanes[0] if lanes else None,
                "lane_correct": case.lane.value in lanes[:1],
                "rows": len(rows) if rows is not None else None,
                "fallback": answer.fallback if answer is not None else None,
                "llm_calls": calls2 - calls,
                "input_tokens": tokens_in2 - tokens_in,
                "output_tokens": tokens_out2 - tokens_out,
                "cost": cost2 - cost,
                "latency_ms": latency,
                "purposes": purposes,
            }
        )
        if done.outcome is not case.expected:
            why = f"ended {done.outcome.value}, expected {case.expected.value}"
            if error is not None:
                why += f" ({error.stage.value}: {error.code})"
            return result.model_copy(update={"reason": why})
        if case.sql is None:
            return result.model_copy(update={"correct": True})
        try:
            want = await self._reference(case.sql)
        except Exception as exc:
            return result.model_copy(update={"reason": f"reference query failed: {exc}"})
        same, why = compare_rows(rows or (), want, ordered=case.ordered)
        return result.model_copy(update={"correct": same, "reason": why})
