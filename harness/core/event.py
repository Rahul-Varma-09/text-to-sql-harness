"""Events: the append-only log that memory (P3.9) and the task board (P6.9) project from."""

from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, NonNegativeInt

from harness.core._base import CoreModel, DottedName, NonEmptyStr


class EventDraft(CoreModel):
    """An event before the store assigns its stream position."""

    type: DottedName
    """What happened, e.g. ``question.asked``, ``ir.resolved``, ``task.created``."""
    actor_id: NonEmptyStr
    """subject_id of the Principal that caused it."""
    occurred_at: AwareDatetime
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    trace_id: NonEmptyStr | None = None


class Event(EventDraft):
    """A stored event. ``seq`` is gap-free and starts at 0 within its stream."""

    id: UUID
    stream_id: NonEmptyStr
    seq: NonNegativeInt
