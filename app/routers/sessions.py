"""Conversations at ROUTE_SESSIONS (P4.3): a user's history, and one conversation to resume.

``GET`` lists the signed-in user's conversations, most recently started first (``limit``,
at most ``MAX_HISTORY``). ``GET /{session_id}`` returns a conversation's turns; another
user's is 403, an unknown one 404.

``POST /{session_id}/turns/{turn}/feedback`` (P4.4) records the owner's rating of a finished
turn, ``{"rating": "up" | "down", "correction": "..."}``; the latest rating counts. It goes in
the conversation's log and on the runtime feedback stream. A turn still being answered is
409."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from app.container import Container
from app.dependencies import CurrentPrincipal, get_container
from harness.core import ConcurrencyConflictError
from harness.memory import (
    MAX_HISTORY,
    ConversationSummary,
    Rating,
    Turn,
    TurnClosedError,
    WorkingSet,
)

router = APIRouter(tags=["sessions"])
Deps = Annotated[Container, Depends(get_container)]


@router.get("", response_model=list[ConversationSummary])
async def history(
    principal: CurrentPrincipal,
    container: Deps,
    limit: Annotated[int, Query(ge=1, le=MAX_HISTORY)] = MAX_HISTORY,
) -> list[ConversationSummary]:
    return await container.memory.history(principal, limit)


@router.get("/{session_id}", response_model=WorkingSet)
async def conversation(session_id: str, principal: CurrentPrincipal, container: Deps) -> WorkingSet:
    return await container.memory.load(session_id, principal)


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rating: Rating
    correction: str = ""
    """What the answer should have been; kept with a ``down`` rating only."""


@router.post("/{session_id}/turns/{turn}/feedback", response_model=Turn)
async def feedback(
    session_id: str, turn: int, body: FeedbackBody, principal: CurrentPrincipal, container: Deps
) -> Turn:
    limit = container.settings.query.max_question_chars
    if len(body.correction) > limit:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"a correction is at most {limit} characters"
        )
    try:
        state = await container.memory.feedback(
            session_id, principal, turn=turn, rating=body.rating, correction=body.correction
        )
    except (TurnClosedError, ConcurrencyConflictError) as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return next(t for t in state.turns if t.number == turn)
