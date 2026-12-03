"""The review queue at ROUTE_REVIEW, for data stewards, domain heads and admins: what needs a
person, highest impact x uncertainty first; approve or reject in bulk at the versions seen."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.container import Container
from app.dependencies import get_container, require_roles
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
