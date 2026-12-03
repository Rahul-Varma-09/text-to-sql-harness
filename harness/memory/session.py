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
==================  ==========================================================

The **working set** is a pure fold over those events (``project``), so it can be rebuilt
from the log at any time, or as it stood at any sequence number (``upto_seq``): the state
after event *n* is exactly the fold of events 0..n. Event types it doesn't know are skipped,
so later phases can add their own. Follow-ups build on the **base**: the latest answered turn
that resolved a query (a failed turn never becomes the base)."""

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
    QueryIR,
)

STREAM_PREFIX: Final = "session:"

SESSION_STARTED: Final = "session.started"
QUESTION_ASKED: Final = "question.asked"
ROUTE_DECIDED: Final = "route.decided"
IR_RESOLVED: Final = "ir.resolved"
ANSWER_GIVEN: Final = "answer.given"
TURN_FAILED: Final = "turn.failed"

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
        return await self._record(state, principal, QUESTION_ASKED, {"question": question})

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
