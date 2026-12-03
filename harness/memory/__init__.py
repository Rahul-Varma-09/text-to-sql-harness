"""Conversation memory: the append-only session log, the working set projected from it, and
IR deltas that turn follow-ups into changes to the previous query (P3.9)."""

from harness.memory.delta import IRDelta, MergeError, MergeResult, merge
from harness.memory.session import (
    ANSWER_GIVEN,
    CONVERSATION_LISTED,
    IR_RESOLVED,
    MAX_HISTORY,
    QUESTION_ASKED,
    ROUTE_DECIDED,
    SESSION_STARTED,
    TURN_FAILED,
    ConversationSummary,
    SessionMemory,
    Turn,
    TurnClosedError,
    WorkingSet,
    apply,
    history_id,
    project,
    stream_id,
)

__all__ = [
    "ANSWER_GIVEN",
    "CONVERSATION_LISTED",
    "IR_RESOLVED",
    "MAX_HISTORY",
    "QUESTION_ASKED",
    "ROUTE_DECIDED",
    "SESSION_STARTED",
    "TURN_FAILED",
    "ConversationSummary",
    "IRDelta",
    "MergeError",
    "MergeResult",
    "SessionMemory",
    "Turn",
    "TurnClosedError",
    "WorkingSet",
    "apply",
    "history_id",
    "merge",
    "project",
    "stream_id",
]
