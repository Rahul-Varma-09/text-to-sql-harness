"""Conversation memory (P3.9): an append-only event stream per session, and the working set
projected from it.

Every step of a turn is an event in the stream ``session:<id>``:

==================  ==========================================================
``session.started`` the owner (who may read and write the session)
``question.asked``  a turn opens with the user's question
``route.decided``   the lane the router chose, and why
``ir.resolved``     the query the turn settled on: generated (L1), or merged
                    from the previous one (L0) with the list of changes
``answer.given``    the headline and shape of the answer; the turn is answered
``turn.failed``     the stage that stopped the turn, and why
``turn.recorded``   everything the user was shown for a finished turn (the
                    ask stream's events), so reopening it later shows the
                    same answer: rows, chart, narrative, steps
==================  ==========================================================

The **working set** is a pure fold over those events (``project``), so it can be rebuilt
from the log at any time, or as it stood at any sequence number (``upto_seq``): the state
after event *n* is exactly the fold of events 0..n. Event types it doesn't know are skipped,
so later phases can add their own. Follow-ups build on the **base**: the latest answered turn
that resolved a query (a failed turn never becomes the base)."""

import asyncio
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Final, Literal
from uuid import uuid4

from pydantic import JsonValue

from harness.core import (
    NEW_STREAM,
    AccessDeniedError,
    Clock,
    CoreModel,
    Event,
    EventDraft,
    EventStore,
    HarnessError,
    NotFoundError,
    Principal,
    PrincipalKind,
    QueryIR,
)

STREAM_PREFIX: Final = "session:"
HISTORY_PREFIX: Final = "history:"
"""Per-owner stream indexing their conversations, newest last: one event per conversation,
written when its first question is asked (a conversation never asked in isn't listed, nor one
an agent started for its own working questions)."""
CONVERSATION_LISTED: Final = "conversation.listed"
MAX_HISTORY: Final = 100
"""Most conversations one history request returns."""

SESSION_STARTED: Final = "session.started"
QUESTION_ASKED: Final = "question.asked"
ROUTE_DECIDED: Final = "route.decided"
IR_RESOLVED: Final = "ir.resolved"
ANSWER_GIVEN: Final = "answer.given"
TURN_FAILED: Final = "turn.failed"
FEEDBACK_GIVEN: Final = "feedback.given"
TURN_RECORDED: Final = "turn.recorded"
FEEDBACK_STREAM: Final = "feedback"
"""Runtime feedback from every conversation, one event per rating, with the question, query
and headline it rates: what reviewers and eval curation read without opening each log."""

Rating = Literal["up", "down"]

TurnStatus = Literal["open", "answered", "failed"]


class TurnClosedError(HarnessError):
    """A step was recorded with no open turn (the last one is answered or failed)."""


class Turn(CoreModel):
    number: int
    """1, 2, 3... within the session."""
    question: str
    asked_at: datetime
    status: TurnStatus = "open"
    route: str | None = None
    route_reason: str = ""
    ir: QueryIR | None = None
    via: Literal["generated", "merged"] | None = None
    changes: tuple[str, ...] = ()
    """For a merged query: what the follow-up changed."""
    headline: str = ""
    rows: int | None = None
    failure: str = ""
    """``stage: reason`` for a failed turn."""
    rating: Rating | None = None
    """The owner's latest feedback on the turn, if any."""
    correction: str = ""
    """What the owner said the answer should have been (with a ``down`` rating)."""
    transcript: tuple[JsonValue, ...] = ()
    """The ask stream's events as the user saw them (``turn.recorded``), oldest first; empty
    for a turn recorded before transcripts were kept, or one the user left mid-way."""
    first_seq: int
    last_seq: int


class WorkingSet(CoreModel):
    session_id: str
    owner: str | None = None
    started_at: datetime | None = None
    turns: tuple[Turn, ...] = ()
    last_seq: int = NEW_STREAM
    """The stream position this state reflects; ``NEW_STREAM`` before any event."""

    @property
    def open_turn(self) -> Turn | None:
        last = self.turns[-1] if self.turns else None
        return last if last is not None and last.status == "open" else None

    @property
    def base(self) -> Turn | None:
        """The latest answered turn with a query: what a follow-up changes."""
        for turn in reversed(self.turns):
            if turn.status == "answered" and turn.ir is not None:
                return turn
        return None


def stream_id(session_id: str) -> str:
    return f"{STREAM_PREFIX}{session_id}"


def history_id(owner: str) -> str:
    return f"{HISTORY_PREFIX}{owner}"


class ConversationSummary(CoreModel):
    """One line of a user's history: enough to recognise a conversation and reopen it."""

    session_id: str
    title: str
    """The conversation's first question."""
    started_at: datetime
    last_asked_at: datetime
    turns: int
    last_question: str
    last_headline: str = ""
    """The last answered turn's headline, if any."""


def _with_turn(state: WorkingSet, event: Event, **changes: object) -> WorkingSet:
    turn = state.open_turn
    if turn is None:
        return state.model_copy(update={"last_seq": event.seq})  # nothing open: skip
    updated = turn.model_copy(update={**changes, "last_seq": event.seq})
    return state.model_copy(update={"turns": (*state.turns[:-1], updated), "last_seq": event.seq})


def apply(state: WorkingSet, event: Event) -> WorkingSet:
    """One event folded into the working set."""
    payload = event.payload
    match event.type:
        case "session.started":
            return state.model_copy(
                update={
                    "owner": str(payload.get("owner", event.actor_id)),
                    "started_at": event.occurred_at,
                    "last_seq": event.seq,
                }
            )
        case "question.asked":
            turn = Turn(
                number=len(state.turns) + 1,
                question=str(payload.get("question", "")),
                asked_at=event.occurred_at,
                first_seq=event.seq,
                last_seq=event.seq,
            )
            return state.model_copy(update={"turns": (*state.turns, turn), "last_seq": event.seq})
        case "route.decided":
            return _with_turn(
                state,
                event,
                route=str(payload.get("route", "")),
                route_reason=str(payload.get("reason", "")),
            )
        case "ir.resolved":
            via = payload.get("via")
            return _with_turn(
                state,
                event,
                ir=QueryIR.model_validate(payload.get("ir")),
                via=via if via in ("generated", "merged") else None,
                changes=tuple(str(c) for c in _list(payload.get("changes"))),
            )
        case "answer.given":
            rows = payload.get("rows")
            return _with_turn(
                state,
                event,
                status="answered",
                headline=str(payload.get("headline", "")),
                rows=rows if isinstance(rows, int) else None,
            )
        case "turn.failed":
            return _with_turn(
                state,
                event,
                status="failed",
                failure=f"{payload.get('stage', '')}: {payload.get('reason', '')}",
            )
        case "feedback.given":
            number, rating = payload.get("turn"), payload.get("rating")
            if not isinstance(number, int) or rating not in ("up", "down"):
                return state.model_copy(update={"last_seq": event.seq})
            turns = tuple(
                t.model_copy(
                    update={
                        "rating": rating,
                        "correction": str(payload.get("correction", "")),
                        "last_seq": event.seq,
                    }
                )
                if t.number == number
                else t
                for t in state.turns
            )
            return state.model_copy(update={"turns": turns, "last_seq": event.seq})
        case "turn.recorded":
            number, events = payload.get("turn"), payload.get("events")
            if not isinstance(number, int) or not isinstance(events, list):
                return state.model_copy(update={"last_seq": event.seq})
            turns = tuple(
                t.model_copy(update={"transcript": tuple(events), "last_seq": event.seq})
                if t.number == number
                else t
                for t in state.turns
            )
            return state.model_copy(update={"turns": turns, "last_seq": event.seq})
        case _:
            return state.model_copy(update={"last_seq": event.seq})  # a later phase's event


def _list(value: JsonValue | None) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def project(
    session_id: str, events: Iterable[Event], state: WorkingSet | None = None
) -> WorkingSet:
    """Fold ``events`` (in ``seq`` order) into the working set, from scratch or onward from
    ``state``."""
    current = state or WorkingSet(session_id=session_id)
    for event in events:
        current = apply(current, event)
    return current


def _summary(state: WorkingSet | None) -> ConversationSummary | None:
    if state is None or not state.turns:
        return None
    first, last = state.turns[0], state.turns[-1]
    answered = [t for t in state.turns if t.status == "answered" and t.headline]
    return ConversationSummary(
        session_id=state.session_id,
        title=first.question,
        started_at=state.started_at or first.asked_at,
        last_asked_at=last.asked_at,
        turns=len(state.turns),
        last_question=last.question,
        last_headline=answered[-1].headline if answered else "",
    )


class SessionMemory:
    def __init__(self, events: EventStore, clock: Clock) -> None:
        self._events = events
        self._clock = clock

    # ------------------------------------------------------------------ reading

    async def start(self, principal: Principal) -> WorkingSet:
        session_id = str(uuid4())
        state = WorkingSet(session_id=session_id)
        return await self._record(
            state, principal, SESSION_STARTED, {"owner": self._owner(principal)}
        )

    async def load(
        self, session_id: str, principal: Principal, *, upto_seq: int | None = None
    ) -> WorkingSet:
        """The working set from the log, as it stood after event ``upto_seq`` if given."""
        events = await self._events.read(stream_id(session_id), 0, upto_seq)
        if not events:
            raise NotFoundError(f"session {session_id} does not exist")
        state = project(session_id, events)
        self._check_owner(state, principal)
        return state

    # ------------------------------------------------------------------ a turn's steps

    async def ask(self, state: WorkingSet, principal: Principal, question: str) -> WorkingSet:
        self._check_owner(state, principal)
        if state.open_turn is not None:
            raise TurnClosedError(f"turn {state.open_turn.number} is still open")
        first = not state.turns
        asked = await self._record(state, principal, QUESTION_ASKED, {"question": question})
        # the conversation now has a title: list it in its owner's history, unless an agent
        # started it (its working questions for an investigation aren't the user's chats)
        if first and principal.kind is not PrincipalKind.AGENT:
            listed = EventDraft(
                type=CONVERSATION_LISTED,
                actor_id=principal.subject_id,
                occurred_at=self._clock.now(),
                payload={"session_id": state.session_id, "title": question},
            )
            await self._events.append(history_id(self._owner(principal)), [listed])
        return asked

    async def feedback(
        self,
        session_id: str,
        principal: Principal,
        *,
        turn: int,
        rating: Rating,
        correction: str = "",
    ) -> WorkingSet:
        """Record the owner's rating of a finished turn (the latest one counts), in the
        conversation's log and on the runtime feedback stream. A correction goes with a
        ``down`` rating only."""
        state = await self.load(session_id, principal)
        found = next((t for t in state.turns if t.number == turn), None)
        if found is None:
            raise NotFoundError(f"conversation {session_id} has no turn {turn}")
        if found.status == "open":
            raise TurnClosedError(f"turn {turn} is still being answered")
        text = correction.strip() if rating == "down" else ""
        rated = await self._record(
            state, principal, FEEDBACK_GIVEN, {"turn": turn, "rating": rating, "correction": text}
        )
        runtime = EventDraft(
            type=FEEDBACK_GIVEN,
            actor_id=principal.subject_id,
            occurred_at=self._clock.now(),
            payload={
                "session_id": session_id,
                "turn": turn,
                "owner": self._owner(principal),
                "rating": rating,
                "correction": text,
                "question": found.question,
                "route": found.route,
                "status": found.status,
                "headline": found.headline,
                "ir": found.ir.model_dump(mode="json") if found.ir else None,
            },
        )
        await self._events.append(FEEDBACK_STREAM, [runtime])
        return rated

    async def history(self, principal: Principal, limit: int) -> list[ConversationSummary]:
        """The principal's conversations, most recently started first, at most ``limit``
        (capped at ``MAX_HISTORY``)."""
        listed = await self._events.read(history_id(self._owner(principal)))
        ids = list(dict.fromkeys(str(e.payload.get("session_id")) for e in reversed(listed)))
        wanted = ids[: max(0, min(limit, MAX_HISTORY))]
        states = await asyncio.gather(*(self._summary_state(i) for i in wanted))
        return [summary for state in states if (summary := _summary(state)) is not None]

    async def _summary_state(self, session_id: str) -> WorkingSet | None:
        events = await self._events.read(stream_id(session_id))
        return project(session_id, events) if events else None

    async def decide(
        self, state: WorkingSet, principal: Principal, route: str, reason: str
    ) -> WorkingSet:
        return await self._step(state, principal, ROUTE_DECIDED, {"route": route, "reason": reason})

    async def resolve(
        self,
        state: WorkingSet,
        principal: Principal,
        ir: QueryIR,
        *,
        via: Literal["generated", "merged"],
        changes: Sequence[str] = (),
    ) -> WorkingSet:
        payload: dict[str, JsonValue] = {
            "ir": ir.model_dump(mode="json"),
            "via": via,
            "changes": list(changes),
        }
        return await self._step(state, principal, IR_RESOLVED, payload)

    async def answer(
        self,
        state: WorkingSet,
        principal: Principal,
        *,
        headline: str,
        rows: int,
        truncated: bool,
        fallback: bool,
        chart: str,
    ) -> WorkingSet:
        payload: dict[str, JsonValue] = {
            "headline": headline,
            "rows": rows,
            "truncated": truncated,
            "fallback": fallback,
            "chart": chart,
        }
        return await self._step(state, principal, ANSWER_GIVEN, payload)

    async def fail(
        self, state: WorkingSet, principal: Principal, *, stage: str, reason: str
    ) -> WorkingSet:
        return await self._step(state, principal, TURN_FAILED, {"stage": stage, "reason": reason})

    async def record(
        self, state: WorkingSet, principal: Principal, *, turn: int, events: Sequence[JsonValue]
    ) -> WorkingSet:
        """Keep what the user was shown for ``turn`` once it is closed (answered or failed),
        so the conversation reopens as it was."""
        self._check_owner(state, principal)
        found = next((t for t in state.turns if t.number == turn), None)
        if found is None:
            raise NotFoundError(f"conversation {state.session_id} has no turn {turn}")
        if found.status == "open":
            raise TurnClosedError(f"turn {turn} is still being answered")
        return await self._record(
            state, principal, TURN_RECORDED, {"turn": turn, "events": list(events)}
        )

    # ------------------------------------------------------------------ internals

    async def _step(
        self, state: WorkingSet, principal: Principal, kind: str, payload: dict[str, JsonValue]
    ) -> WorkingSet:
        self._check_owner(state, principal)
        turn = state.open_turn
        if turn is None:
            raise TurnClosedError(f"no open turn to record {kind} in")
        return await self._record(state, principal, kind, {"turn": turn.number, **payload})

    async def _record(
        self, state: WorkingSet, principal: Principal, kind: str, payload: dict[str, JsonValue]
    ) -> WorkingSet:
        """Append after ``state.last_seq`` exactly: a writer working from a stale state gets
        ``ConcurrencyConflictError`` instead of interleaving its turn with another's."""
        draft = EventDraft(
            type=kind,
            actor_id=principal.subject_id,
            occurred_at=self._clock.now(),
            payload=payload,
        )
        stored = await self._events.append(
            stream_id(state.session_id), [draft], expected_last_seq=state.last_seq
        )
        return project(state.session_id, stored, state)

    @staticmethod
    def _owner(principal: Principal) -> str:
        """An agent's sessions belong to the user it acts for."""
        return principal.on_behalf_of or principal.subject_id

    def _check_owner(self, state: WorkingSet, principal: Principal) -> None:
        if state.owner is not None and state.owner != self._owner(principal):
            raise AccessDeniedError("this conversation belongs to another user")
