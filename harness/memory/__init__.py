"""Conversation memory: the append-only session log, the working set projected from it, and
IR deltas that turn follow-ups into changes to the previous query (P3.9)."""

from harness.memory.delta import IRDelta, MergeError, MergeResult, merge
from harness.memory.session import (
    ANSWER_GIVEN,
    IR_RESOLVED,
    QUESTION_ASKED,
    ROUTE_DECIDED,
    SESSION_STARTED,
    TURN_FAILED,
    SessionMemory,
    Turn,
    TurnClosedError,
    WorkingSet,
    apply,
    project,
    stream_id,
)

__all__ = [
    "ANSWER_GIVEN",
    "IR_RESOLVED",
    "QUESTION_ASKED",
    "ROUTE_DECIDED",
    "SESSION_STARTED",
    "TURN_FAILED",
    "IRDelta",
    "MergeError",
    "MergeResult",
    "SessionMemory",
    "Turn",
    "TurnClosedError",
    "WorkingSet",
    "apply",
    "merge",
    "project",
    "stream_id",
]
