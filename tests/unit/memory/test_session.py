"""P3.9 working-set projection: a pure fold over events. Replaying any prefix of a stream gives
exactly the state that existed after its last event (Hypothesis over random conversations);
unknown event types are skipped; steps without an open turn change nothing."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import JsonValue

from harness.core import Event, QueryIR
from harness.memory import WorkingSet, apply, project

START = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
IR = QueryIR(metrics=("orders.revenue",)).model_dump(mode="json")


def _event(seq: int, kind: str, **payload: JsonValue) -> Event:
    return Event(
        id=uuid4(),
        stream_id="session:s1",
        seq=seq,
        type=kind,
        actor_id="u-asha",
        occurred_at=START + timedelta(seconds=seq),
        payload=payload,
    )


STEPS: dict[str, dict[str, JsonValue]] = {
    "question.asked": {"question": "q"},
    "route.decided": {"route": "L1", "reason": "r"},
    "ir.resolved": {"ir": IR, "via": "generated", "changes": []},
    "answer.given": {"headline": "h", "rows": 1},
    "turn.failed": {"stage": "validate", "reason": "x"},
    "turn.recorded": {"turn": 1, "events": [{"type": "done"}]},
    "task.created": {"title": "a later phase's event"},
}


@st.composite
def conversations(draw: st.DrawFn) -> list[Event]:
    kinds = draw(st.lists(st.sampled_from(list(STEPS)), max_size=25))
    events = [_event(0, "session.started", owner="u-asha")]
    for kind in kinds:
        events.append(_event(len(events), kind, **STEPS[kind]))
    return events


@settings(max_examples=60, deadline=None)
@given(conversations())
def test_replaying_a_prefix_gives_the_state_after_its_last_event(events: list[Event]) -> None:
    state = WorkingSet(session_id="s1")
    for k, event in enumerate(events):
        state = apply(state, event)
        assert project("s1", events[: k + 1]) == state
        assert state.last_seq == k
    # turns are numbered in order
    assert [t.number for t in state.turns] == list(range(1, len(state.turns) + 1))
    # the base is an answered turn with a query, and the latest such
    answered = [t for t in state.turns if t.status == "answered" and t.ir is not None]
    assert state.base == (answered[-1] if answered else None)


def test_a_turn_is_built_from_its_steps() -> None:
    events = [
        _event(0, "session.started", owner="u-asha"),
        _event(1, "question.asked", question="revenue last month"),
        _event(2, "route.decided", route="L1", reason="a new question"),
        _event(3, "ir.resolved", ir=IR, via="generated", changes=[]),
        _event(4, "answer.given", headline="Revenue was ₹10.", rows=1),
    ]
    state = project("s1", events)
    (turn,) = state.turns
    assert (turn.number, turn.question, turn.route, turn.route_reason) == (
        1,
        "revenue last month",
        "L1",
        "a new question",
    )
    assert (turn.ir, turn.via, turn.headline, turn.rows, turn.status) == (
        QueryIR(metrics=("orders.revenue",)),
        "generated",
        "Revenue was ₹10.",
        1,
        "answered",
    )
    assert (turn.first_seq, turn.last_seq, turn.asked_at) == (1, 4, START + timedelta(seconds=1))
    assert (state.owner, state.started_at) == ("u-asha", START)


def test_unknown_events_and_steps_outside_a_turn_change_nothing_but_the_position() -> None:
    events = [
        _event(0, "session.started", owner="u-asha"),
        _event(1, "route.decided", route="L1", reason="no turn is open"),
        _event(2, "task.created", title="from a later phase"),
    ]
    state = project("s1", events)
    assert (state.turns, state.last_seq) == ((), 2)


def test_a_recorded_transcript_goes_on_its_turn() -> None:
    shown: list[JsonValue] = [{"type": "answer", "answer": {"headline": "h"}}, {"type": "done"}]
    events = [
        _event(0, "session.started", owner="u-asha"),
        _event(1, "question.asked", question="q1"),
        _event(2, "answer.given", headline="h", rows=1),
        _event(3, "question.asked", question="q2"),
        _event(4, "turn.recorded", turn=1, events=shown),
        _event(5, "turn.recorded", turn=9, events=shown),  # no such turn
        _event(6, "turn.recorded", turn=2, events="not a list"),
    ]
    state = project("s1", events)
    assert state.turns[0].transcript == tuple(shown)
    assert state.turns[1].transcript == ()
    assert state.last_seq == 6
