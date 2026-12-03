"""Conversations at ROUTE_SESSIONS (P4.3): a user's history, and one conversation to resume.

``GET`` lists the signed-in user's conversations, most recently started first (``limit``,
at most ``MAX_HISTORY``). ``GET /{session_id}`` returns a conversation's turns; another
user's is 403, an unknown one 404. Both read the memory event log; nothing here writes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.container import Container
from app.dependencies import CurrentPrincipal, get_container
from harness.memory import MAX_HISTORY, ConversationSummary, WorkingSet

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
