"""Sources at ROUTE_SOURCES: list, register, test and run them (data engineers and admins),
and browse their catalogs (also stewards, domain heads and analysts).

Connection details come from settings only; responses carry redacted DSNs and scrubbed
connection-test details, never a password."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.container import Container
from app.dependencies import get_container, require_roles
from harness.core import Principal, Role
from harness.jobs import JobTicket
from harness.knowledge import (
    ConnectionTest,
    ObjectDetail,
    ObjectSummary,
    RelationshipView,
    SourceNotRegisteredError,
    SourceView,
)

router = APIRouter(tags=["sources"])
Engineer = Annotated[Principal, Depends(require_roles(Role.DATA_ENGINEER, Role.ADMIN))]
CATALOG_READERS = (
    Role.DATA_ENGINEER,
    Role.DATA_STEWARD,
    Role.DOMAIN_HEAD,
    Role.ANALYST,
    Role.ADMIN,
)
Reader = Annotated[Principal, Depends(require_roles(*CATALOG_READERS))]
Deps = Annotated[Container, Depends(get_container)]


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: bool = False
    """Re-run every object, not only new or changed ones (e.g. to refresh profiles)."""


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=63)
    display_name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)


@router.get("", response_model=list[SourceView])
async def list_sources(_: Reader, container: Deps) -> list[SourceView]:
    return await container.sources.list()


@router.get("/{source_id}", response_model=SourceView)
async def get_source(source_id: str, _: Reader, container: Deps) -> SourceView:
    return await container.sources.get(source_id)


@router.post("", response_model=SourceView, status_code=status.HTTP_200_OK)
async def register_source(body: Registration, _: Engineer, container: Deps) -> SourceView:
    """Register (or update) a configured source in the catalog. Idempotent."""
    return await container.sources.register(body.source_id, body.display_name, body.description)


@router.post("/{source_id}/test", response_model=ConnectionTest)
async def check_connection(source_id: str, _: Engineer, container: Deps) -> ConnectionTest:
    return await container.sources.test_connection(source_id)


@router.post("/{source_id}/runs", response_model=JobTicket, status_code=status.HTTP_202_ACCEPTED)
async def start_run(
    source_id: str,
    _: Engineer,
    container: Deps,
    response: Response,
    tasks: BackgroundTasks,
    body: RunRequest | None = None,
) -> JobTicket:
    """Start an ingestion run. With a broker it is queued for a worker (202, follow it through
    the source's ``last_run``); without one it runs in the request (200, with the run). Only
    new or changed objects are processed unless ``force`` is set."""
    view = await container.sources.get(source_id)
    if not view.registered:
        raise SourceNotRegisteredError(f"register source {source_id!r} before ingesting it")
    ticket = await container.jobs.submit_ingest(source_id, force=body.force if body else False)
    if ticket.state == "succeeded":
        response.status_code = status.HTTP_200_OK
        # ran in the request: cards, value index and the Cube model follow the new catalog
        # (a worker does the same after a queued run)
        tasks.add_task(container.semantic_changed)
    return ticket


# ---------------------------------------------------------------- catalog (read-only)


@router.get("/{source_id}/objects", response_model=list[ObjectSummary])
async def list_objects(
    source_id: str, _: Reader, container: Deps, include_removed: bool = False
) -> list[ObjectSummary]:
    """The source's objects with counts of grouped and described columns."""
    return await container.catalog.objects(source_id, include_removed=include_removed)


@router.get("/{source_id}/objects/{namespace}/{name}", response_model=ObjectDetail)
async def get_object(
    source_id: str, namespace: str, name: str, _: Reader, container: Deps
) -> ObjectDetail:
    """One object: keys, columns with profile, group and description, and its joins."""
    return await container.catalog.object(source_id, namespace, name)


@router.get("/{source_id}/relationships", response_model=list[RelationshipView])
async def list_relationships(source_id: str, _: Reader, container: Deps) -> list[RelationshipView]:
    return await container.catalog.relationships(source_id)
