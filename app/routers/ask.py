"""Ask at ROUTE_ASK (P3.11): a question in, a stream of events out.

``POST`` streams server-sent events (``text/event-stream``): each event is ``event: <type>``
and ``data: <json>``, in the order ``session``, ``status``..., ``lane``, ``query``,
``cache`` (on a hit), ``result``, ``answer``, and always ``done`` last; ``error`` comes before
``done`` when a stage stops the turn. Browsers read it with ``fetch`` (an ``EventSource`` can't
POST). The session is resolved before streaming: an unknown id is 404, another user's 403.

``GET /sessions/{session_id}`` returns a conversation's turns, to resume it."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.container import Container
from app.dependencies import CurrentPrincipal, get_container
from harness.memory import WorkingSet
from harness.query import AskEvent

router = APIRouter(tags=["ask"])
Deps = Annotated[Container, Depends(get_container)]
STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
EVENTS_DOC = (
    "A stream of server-sent events: `session`, `status` (before each stage), `lane`, "
    "`query`, `cache` (on a hit), `result`, `answer`, `error` (when a stage stops the turn) "
    "and always `done` last, with the outcome."
)


class AskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1)
    """The input guard refuses what is too long or isn't a question (as a ``refused`` turn)."""
    session_id: str | None = None
    """Continue this conversation; empty starts a new one."""
    max_age_s: float | None = Field(default=None, ge=0)
    """Use cached data only when younger than this; 0 asks for fresh data."""


def frame(event: AskEvent) -> str:
    return f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"


@router.post(
    "",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}, "description": EVENTS_DOC}},
)
async def ask(body: AskBody, principal: CurrentPrincipal, container: Deps) -> StreamingResponse:
    pipeline = container.ask
    state = await pipeline.session(principal, body.session_id)

    async def frames() -> AsyncIterator[str]:
        async for event in pipeline.ask(body.question, state, principal, max_age_s=body.max_age_s):
            yield frame(event)

    return StreamingResponse(frames(), media_type="text/event-stream", headers=STREAM_HEADERS)


@router.get("/sessions/{session_id}", response_model=WorkingSet)
async def conversation(session_id: str, principal: CurrentPrincipal, container: Deps) -> WorkingSet:
    return await container.memory.load(session_id, principal)
