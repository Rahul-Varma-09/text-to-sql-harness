"""Session memory over an event store: every implementation of the EventStore port must give
the same conversations. Run on the in-memory store (T2) and on Postgres (T3)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from harness.core import (
    AccessDeniedError,
    ConcurrencyConflictError,
    EventStore,
    FakeClock,
    NotFoundError,
    Principal,
    PrincipalKind,
    QueryIR,
    Role,
)
from harness.memory import (
    FEEDBACK_STREAM,
    IRDelta,
    SessionMemory,
    TurnClosedError,
    WorkingSet,
    merge,
)

START = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
FIRST = QueryIR(metrics=("shipments.shipment_count",), dimensions=("shipments.channel",))


def user(subject: str = "u-asha") -> Principal:
    return Principal(
        subject_id=subject,
        kind=PrincipalKind.USER,
        display_name=subject,
        roles=frozenset({Role.VIEWER}),
        db_role="harness_ro",
    )


def agent_for(subject: str) -> Principal:
    return Principal(
        subject_id="agent-analyst",
        kind=PrincipalKind.AGENT,
        display_name="Analyst",
        roles=frozenset({Role.ANALYST}),
        db_role="harness_ro",
        on_behalf_of=subject,
    )


async def answered_turn(
    memory: SessionMemory,
    state: WorkingSet,
    question: str,
    ir: QueryIR,
    *,
    via: str = "generated",
    by: Principal | None = None,
) -> WorkingSet:
    who = by or user()
    state = await memory.ask(state, who, question)
    state = await memory.decide(state, who, "L1" if via == "generated" else "L0", "because")
    state = await memory.resolve(state, who, ir, via=via, changes=())  # type: ignore[arg-type]
    return await memory.answer(
        state,
        who,
        headline=f"answer to {question}",
        rows=3,
        truncated=False,
        fallback=False,
        chart="bar",
    )


class SessionMemoryContract:
    @pytest.fixture
    def events(self) -> EventStore:
        raise NotImplementedError("override the `events` fixture")

    @pytest.fixture
    def memory(self, events: EventStore) -> SessionMemory:
        return SessionMemory(events, FakeClock(START, tick=timedelta(seconds=1)))

    async def test_a_conversation_is_rebuilt_from_its_log(self, memory: SessionMemory) -> None:
        state = await memory.start(user())
        state = await answered_turn(memory, state, "shipments by channel", FIRST)
        follow = merge(FIRST, IRDelta(replace_dimensions=("vehicles.vehicle_type",)))
        state = await memory.ask(state, user(), "now by vehicle type")
        state = await memory.decide(state, user(), "L0", "a follow-up")
        state = await memory.resolve(state, user(), follow.ir, via="merged", changes=follow.changes)
        state = await memory.answer(
            state, user(), headline="h", rows=2, truncated=False, fallback=False, chart="bar"
        )

        loaded = await memory.load(state.session_id, user())
        assert loaded == state
        assert loaded.owner == "u-asha"
        assert [(t.number, t.question, t.route, t.via, t.status) for t in loaded.turns] == [
            (1, "shipments by channel", "L1", "generated", "answered"),
            (2, "now by vehicle type", "L0", "merged", "answered"),
        ]
        assert loaded.turns[1].changes == follow.changes
        assert loaded.base is not None
        assert loaded.base.ir == follow.ir
        assert loaded.last_seq == 8  # started + 4 events per turn

    async def test_replay_to_a_sequence_number(self, memory: SessionMemory) -> None:
        state = await memory.start(user())
        state = await answered_turn(memory, state, "shipments by channel", FIRST)
        state = await memory.ask(state, user(), "now by vehicle type")
        at_answer = await memory.load(state.session_id, user(), upto_seq=4)
        assert (at_answer.last_seq, len(at_answer.turns), at_answer.turns[0].status) == (
            4,
            1,
            "answered",
        )
        mid_turn = await memory.load(state.session_id, user(), upto_seq=2)
        assert (mid_turn.turns[0].route, mid_turn.turns[0].ir, mid_turn.turns[0].status) == (
            "L1",
            None,
            "open",
        )
        assert mid_turn.base is None
        just_started = await memory.load(state.session_id, user(), upto_seq=0)
        assert (just_started.turns, just_started.owner) == ((), "u-asha")

    async def test_a_failed_turn_never_becomes_the_base(self, memory: SessionMemory) -> None:
        state = await memory.start(user())
        state = await answered_turn(memory, state, "shipments by channel", FIRST)
        state = await memory.ask(state, user(), "revenue by vehicle type")
        state = await memory.fail(state, user(), stage="validate", reason="not joinable")
        assert state.turns[-1].failure == "validate: not joinable"
        assert state.base is not None
        assert state.base.number == 1

    async def test_steps_need_an_open_turn_and_turns_one_at_a_time(
        self, memory: SessionMemory
    ) -> None:
        state = await memory.start(user())
        with pytest.raises(TurnClosedError):
            await memory.decide(state, user(), "L1", "x")
        state = await memory.ask(state, user(), "q1")
        with pytest.raises(TurnClosedError):
            await memory.ask(state, user(), "q2")

    async def test_a_stale_writer_conflicts(self, memory: SessionMemory) -> None:
        state = await memory.start(user())
        await memory.ask(state, user(), "from one tab")
        with pytest.raises(ConcurrencyConflictError):
            await memory.ask(state, user(), "from another tab, on the old state")
        fresh = await memory.load(state.session_id, user())
        assert [t.question for t in fresh.turns] == ["from one tab"]

    async def test_only_the_owner_reads_and_writes(self, memory: SessionMemory) -> None:
        state = await memory.start(user("u-asha"))
        with pytest.raises(AccessDeniedError):
            await memory.load(state.session_id, user("u-ravi"))
        with pytest.raises(AccessDeniedError):
            await memory.ask(state, user("u-ravi"), "let me in")
        assert (await memory.load(state.session_id, agent_for("u-asha"))).owner == "u-asha"

    async def test_an_unknown_session_is_not_found(self, memory: SessionMemory) -> None:
        with pytest.raises(NotFoundError):
            await memory.load("no-such-session", user())

    async def test_history_lists_conversations_newest_first(self, memory: SessionMemory) -> None:
        me = user(f"u-{uuid4().hex}")  # the log is append-only: each run gets a new owner
        first = await memory.start(me)
        first = await answered_turn(memory, first, "shipments by channel", FIRST, by=me)
        first = await memory.ask(first, me, "now by vehicle type")  # still open
        await memory.start(me)  # never asked in: not listed
        second = await memory.start(me)
        second = await answered_turn(memory, second, "revenue by city", FIRST, by=me)

        history = await memory.history(me, limit=10)
        assert [h.session_id for h in history] == [second.session_id, first.session_id]
        latest, older = history
        assert (latest.title, latest.turns, latest.last_headline) == (
            "revenue by city",
            1,
            "answer to revenue by city",
        )
        assert (older.title, older.turns, older.last_question) == (
            "shipments by channel",
            2,
            "now by vehicle type",
        )
        assert older.last_headline == "answer to shipments by channel"  # the open turn has none
        assert older.last_asked_at > older.started_at
        assert [h.session_id for h in await memory.history(me, limit=1)] == [second.session_id]

    async def test_history_is_the_owners_own(self, memory: SessionMemory) -> None:
        asha, ravi = f"u-asha-{uuid4().hex}", f"u-ravi-{uuid4().hex}"
        mine = await memory.start(user(asha))
        mine = await answered_turn(memory, mine, "shipments by channel", FIRST, by=user(asha))
        theirs = await memory.start(user(ravi))
        await memory.ask(theirs, user(ravi), "revenue by city")

        assert [h.session_id for h in await memory.history(user(asha), limit=10)] == [
            mine.session_id
        ]
        assert [h.title for h in await memory.history(user(ravi), limit=10)] == ["revenue by city"]
        # an agent acting for Asha sees Asha's conversations
        assert [h.session_id for h in await memory.history(agent_for(asha), limit=10)] == [
            mine.session_id
        ]
        assert await memory.history(user(f"u-{uuid4().hex}"), limit=10) == []

    async def test_feedback_rates_a_finished_turn(
        self, memory: SessionMemory, events: EventStore
    ) -> None:
        me = user(f"u-{uuid4().hex}")
        state = await memory.start(me)
        state = await answered_turn(memory, state, "shipments by channel", FIRST, by=me)
        state = await memory.ask(state, me, "now by vehicle type")  # turn 2 is still open

        rated = await memory.feedback(
            state.session_id, me, turn=1, rating="down", correction="  should count trips  "
        )
        assert (rated.turns[0].rating, rated.turns[0].correction) == ("down", "should count trips")
        again = await memory.feedback(
            state.session_id, me, turn=1, rating="up", correction="ignored with a thumbs up"
        )
        assert (again.turns[0].rating, again.turns[0].correction) == ("up", "")  # latest counts
        assert await memory.load(state.session_id, me) == again  # replayed from the log

        logged = await events.read(FEEDBACK_STREAM)
        runtime = [e for e in logged if e.payload["session_id"] == state.session_id]
        assert [(e.payload["rating"], e.payload["correction"]) for e in runtime] == [
            ("down", "should count trips"),
            ("up", ""),
        ]
        assert runtime[0].payload["question"] == "shipments by channel"
        assert runtime[0].payload["ir"] == FIRST.model_dump(mode="json")

        with pytest.raises(TurnClosedError):
            await memory.feedback(state.session_id, me, turn=2, rating="up")
        with pytest.raises(NotFoundError):
            await memory.feedback(state.session_id, me, turn=9, rating="up")
        with pytest.raises(AccessDeniedError):
            await memory.feedback(state.session_id, user(f"u-{uuid4().hex}"), turn=1, rating="up")
