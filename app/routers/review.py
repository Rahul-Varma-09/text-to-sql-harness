"""The review queue at ROUTE_REVIEW, for data stewards, domain heads and admins: what needs a
person, highest impact x uncertainty first; approve or reject in bulk at the versions seen.

``POST /steward`` (P9.7) asks the Metadata Steward agent, acting for the reviewer, to work
through a source's leftovers. It returns proposals, each checked against the catalog as it is
now; it never changes an artifact. The reviewer decides them through ``/decisions``."""

from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.container import Container
from app.dependencies import get_container, require_roles
from harness.agents import (
    CheckedProposal,
    StewardReport,
    check_proposals,
    report_or_note,
    steward_task,
)
from harness.core import Principal, Role
from harness.knowledge import (
    CalibrationReport,
    Decision,
    DecisionItem,
    DecisionResult,
    ReviewItem,
    ReviewPage,
)

router = APIRouter(tags=["review"])
REVIEWERS = (Role.DATA_STEWARD, Role.DOMAIN_HEAD, Role.ADMIN)
Reviewer = Annotated[Principal, Depends(require_roles(*REVIEWERS))]
Deps = Annotated[Container, Depends(get_container)]
MAX_PAGE = 200
MAX_BATCH = 500


class Decisions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Decision
    items: list[DecisionItem] = Field(min_length=1, max_length=MAX_BATCH)
    """Each artifact with the version the reviewer saw."""
    note: str = Field(default="", max_length=2000)
    """Recorded as the reason of every decision in the batch."""


def actor(principal: Principal) -> str:
    """How a reviewer is recorded as an artifact's author (stable across renames)."""
    return f"user:{principal.subject_id}"


@router.get("", response_model=ReviewPage)
async def review_queue(
    _: Reviewer,
    container: Deps,
    source_id: str | None = None,
    kind: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ReviewPage:
    return await container.review.page(source_id=source_id, kind=kind, limit=limit, offset=offset)


@router.get("/calibration", response_model=CalibrationReport)
async def calibration(source_id: str, _: Reviewer, container: Deps) -> CalibrationReport:
    """What the source's reviewed decisions say about the tier thresholds, now."""
    if await container.stores.catalog.get_source(source_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"source {source_id!r} is not registered")
    return await container.calibration.report(source_id)


class StewardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1, max_length=100)
    kind: Literal["column_group", "description", "relationship", "numeric_text"] | None = None
    """Only this kind of leftover; none: every kind."""
    focus: str = Field(default="", max_length=500)
    """What to look at first, in the reviewer's words (e.g. "the trip tables")."""


class StewardView(BaseModel):
    status: Literal["answered", "partial", "failed"]
    task_id: str | None
    report: StewardReport | None
    """None only when the task failed."""
    proposals: list[CheckedProposal]
    """The report's proposals beside each artifact as it is now: decide the ``open`` ones."""
    stopped: str | None
    steps: int
    tools: list[str]
    skill: str | None
    message: str


@router.post("/steward", response_model=StewardView)
async def steward(body: StewardBody, me: Reviewer, container: Deps) -> StewardView:
    """Ask the Metadata Steward for proposals on a source's leftovers; it runs as an agent
    acting for the reviewer, reads only, and answers when it is done."""
    catalog = container.stores.catalog
    if await catalog.get_source(body.source_id) is None:
        missing = f"source {body.source_id!r} is not registered"
        raise HTTPException(status.HTTP_404_NOT_FOUND, missing)
    limit = container.settings.agent.steward_max_proposals
    task = f"{steward_task(body.source_id, body.kind, body.focus)} At most {limit} proposals."
    task_id: str | None = None
    message = "the steward ended without an answer"
    async for update in container.metadata_steward.investigate(task, me, f"steward-{uuid4()}"):
        task_id = update.task_id
        if update.kind == "failed":
            message = update.text
            break
        if update.kind == "finished":
            report = report_or_note(update.text, max_proposals=limit)
            return StewardView(
                status="partial" if update.partial else "answered",
                task_id=task_id,
                report=report,
                proposals=list(await check_proposals(report, catalog, body.source_id)),
                stopped=update.stopped,
                steps=update.steps,
                tools=list(update.tools),
                skill=update.skill,
                message=f"stopped early: {update.stopped}" if update.partial else "",
            )
    return StewardView(
        status="failed",
        task_id=task_id,
        report=None,
        proposals=[],
        stopped=None,
        steps=0,
        tools=[],
        skill=None,
        message=message,
    )


@router.get("/{artifact_id}", response_model=ReviewItem)
async def review_item(artifact_id: str, _: Reviewer, container: Deps) -> ReviewItem:
    """One artifact with its evidence and, for a re-review, the diff since the last decision."""
    found = await container.review.item(artifact_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no artifact {artifact_id!r}")
    return found


@router.post("/decisions", response_model=list[DecisionResult])
async def decide(body: Decisions, principal: Reviewer, container: Deps) -> list[DecisionResult]:
    """Approve or reject each artifact; items that changed since the reviewer saw them come
    back as ``conflict`` and are left alone."""
    return await container.review.decide(
        body.items, body.decision, actor=actor(principal), note=body.note
    )
