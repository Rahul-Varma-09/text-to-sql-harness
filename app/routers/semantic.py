"""The semantic store at ROUTE_SEMANTIC: read by analysts and the people who curate it; changed
by data stewards, domain heads and admins, and only into a model that validates against the
catalog. Metrics are certified only by a Domain Head of their entity's domain (P2.7). Every
change is audited; the trail is readable here."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from app.container import Container
from app.dependencies import get_container, require_roles
from app.index_status import IndexStatus
from harness.core import (
    AuditEntry,
    Entity,
    Identifier,
    JoinStep,
    Metric,
    Principal,
    Role,
    SemanticModel,
    Vocabulary,
    reset_usage_scope,
    set_usage_scope,
)
from harness.knowledge import ValueMatch
from harness.semantic import (
    PURPOSE as DRAFTING_LANE,
)
from harness.semantic import (
    CardHit,
    CardKind,
    CardLevel,
    DraftRun,
    DraftStatus,
    Issue,
    MetricDraft,
)

router = APIRouter(tags=["semantic"])
READERS = (Role.ANALYST, Role.DATA_ENGINEER, Role.DATA_STEWARD, Role.DOMAIN_HEAD, Role.ADMIN)
EDITORS = (Role.DATA_STEWARD, Role.DOMAIN_HEAD, Role.ADMIN)
Reader = Annotated[Principal, Depends(require_roles(*READERS))]
Editor = Annotated[Principal, Depends(require_roles(*EDITORS))]
DomainHead = Annotated[Principal, Depends(require_roles(Role.DOMAIN_HEAD))]
Note = Annotated[str, Query(max_length=2000)]
"""Why: recorded with the change in the audit log."""
Deps = Annotated[Container, Depends(get_container)]


def actor(principal: Principal) -> str:
    return f"user:{principal.subject_id}"


def refresh_cards(container: Container, tasks: BackgroundTasks, *, values: bool = True) -> None:
    """After a change is saved, bring the cards, the value index (``values``) and the Cube
    model up to date without holding up the response (embedding and generating take a
    moment). Overlapping changes share one run at a time (``Container.semantic_changed``)."""
    tasks.add_task(container.semantic_changed, values=values)


class Certification(BaseModel):
    certified: bool
    note: str = Field(default="", max_length=2000)


class MetricRef(BaseModel):
    entity: str
    metric: str


class BulkCertification(Certification):
    metrics: list[MetricRef] = Field(min_length=1)
    """Metrics of any entities the caller heads the domains of: all are changed, or none."""


class Saved(BaseModel):
    warnings: list[Issue]
    """What validation still flags (warnings only: errors refuse the save with 422)."""


@router.get("/model", response_model=SemanticModel)
async def get_model(_: Reader, container: Deps) -> SemanticModel:
    return await container.semantic.model()


@router.get("/issues", response_model=list[Issue])
async def get_issues(_: Reader, container: Deps) -> list[Issue]:
    """The whole model checked against the catalog now (files can change outside the API)."""
    return await container.semantic.issues()


@router.get("/join-path", response_model=list[JoinStep])
async def get_join_path(
    _: Reader,
    container: Deps,
    start: Annotated[str, Query(alias="from")],
    end: Annotated[str, Query(alias="to")],
) -> list[JoinStep]:
    return await container.semantic.join_path(start, end)


@router.get("/entities/{name}", response_model=Entity)
async def get_entity(name: str, _: Reader, container: Deps) -> Entity:
    return await container.semantic.entity(name)


@router.put("/entities/{name}", response_model=Saved)
async def put_entity(
    name: str,
    body: Entity,
    principal: Editor,
    container: Deps,
    tasks: BackgroundTasks,
    note: Note = "",
) -> Saved:
    if body.name != name:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"the body names entity {body.name!r}, not {name!r}",
        )
    warnings = await container.semantic.put_entity(body, actor=actor(principal), note=note)
    refresh_cards(container, tasks)
    return Saved(warnings=warnings)


@router.delete("/entities/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entity(
    name: str, principal: Editor, container: Deps, tasks: BackgroundTasks, note: Note = ""
) -> Response:
    await container.semantic.delete_entity(name, actor=actor(principal), note=note)
    refresh_cards(container, tasks)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/vocabulary", response_model=Saved)
async def put_vocabulary(
    body: Vocabulary, principal: Editor, container: Deps, tasks: BackgroundTasks, note: Note = ""
) -> Saved:
    warnings = await container.semantic.put_vocabulary(body, actor=actor(principal), note=note)
    refresh_cards(container, tasks)
    return Saved(warnings=warnings)


@router.post("/entities/{name}/metrics/{metric}/certification", response_model=Metric)
async def certify(
    name: str,
    metric: str,
    body: Certification,
    principal: DomainHead,
    container: Deps,
    tasks: BackgroundTasks,
) -> Metric:
    """Certify or withdraw certification: only a Domain Head of the entity's domain (403 for
    anyone else), and only while the entity validates."""
    certified = await container.semantic.certify(
        name,
        metric,
        certified=body.certified,
        actor=actor(principal),
        domains=principal.domains,
        note=body.note,
    )
    refresh_cards(container, tasks, values=False)  # certifying changes no dimension's values
    return certified


@router.post("/certifications", response_model=list[Metric])
async def certify_many(
    body: BulkCertification,
    principal: DomainHead,
    container: Deps,
    tasks: BackgroundTasks,
) -> list[Metric]:
    """Certify or withdraw several metrics at once, across entities, with one note: all or
    none (403 if any is outside the caller's domains, 422 if any entity doesn't validate).
    The cards are refreshed once, after the whole batch."""
    changed = await container.semantic.certify_many(
        [(m.entity, m.metric) for m in body.metrics],
        certified=body.certified,
        actor=actor(principal),
        domains=principal.domains,
        note=body.note,
    )
    refresh_cards(container, tasks, values=False)
    return changed


@router.get("/audit", response_model=list[AuditEntry])
async def audit(
    _: Editor,
    container: Deps,
    subject: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[AuditEntry]:
    """Every semantic change, newest first: optionally for one entity or ``entity.metric``."""
    return await container.semantic.audit_trail(subject, limit)


@router.get("/cards/search", response_model=list[CardHit])
async def search_cards(
    _: Reader,
    container: Deps,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    level: CardLevel | None = None,
    kind: CardKind | None = None,
    domain: str | None = None,
    top_k: Annotated[int, Query(ge=1, le=50)] = 10,
) -> list[CardHit]:
    """Cards most like the question, optionally one level (1 domain, 2 entity or table,
    3 member), kind or domain."""
    return await container.cards.index.search(q, top_k=top_k, level=level, kind=kind, domain=domain)


@router.get("/values/resolve", response_model=list[ValueMatch])
async def resolve_values(
    _: Reader,
    container: Deps,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    entity: Annotated[list[str] | None, Query()] = None,
    source: str | None = None,
    modelled_only: bool = False,
    top_k: Annotated[int, Query(ge=1, le=50)] = 10,
) -> list[ValueMatch]:
    """Columns holding a value named in ``q`` ("Pune", or a whole question), best first:
    exact mentions, then columns of the given ``entity`` (repeatable), then modelled ones."""
    if container.cards.values is None:
        return []
    return await container.cards.values.resolve(
        q, top_k=top_k, source=source, entities=entity or (), modelled_only=modelled_only
    )


@router.post("/index/rebuild", response_model=IndexStatus, status_code=status.HTTP_202_ACCEPTED)
async def rebuild_indexes(_: Editor, container: Deps, tasks: BackgroundTasks) -> IndexStatus:
    """Bring the cards and the value index up to date (only what is new or changed is
    embedded) and regenerate the Cube model, in the background (ingestion runs and semantic
    changes do it too; cached answers are kept, as the model didn't change). Returns at once;
    follow it with ``GET /index/rebuild``. A request while a run is under way is folded into
    one more run after it."""
    container.rebuild_requested()
    tasks.add_task(container.refresh_indexes)
    return container.index_progress.status()


@router.get("/index/rebuild", response_model=IndexStatus)
async def rebuild_status(_: Editor, container: Deps) -> IndexStatus:
    """Where the latest refresh in this process stands: stage, units done of the total and
    the share as a percent; when finished, what it rebuilt or why it failed."""
    return container.index_progress.status()


# ---------------------------------------------------------------- metric drafts (P2.6)


class DraftFrom(BaseModel):
    source: Identifier
    """The registered source whose query log is read."""


class Acceptance(BaseModel):
    name: Identifier | None = None
    """Rename the metric; the drafted name when left out."""
    note: str = Field(default="", max_length=2000)


class Dismissal(BaseModel):
    note: str = Field(default="", max_length=2000)


@router.get("/drafts", response_model=list[MetricDraft])
async def list_drafts(
    _: Reader, container: Deps, status_: Annotated[DraftStatus | None, Query(alias="status")] = None
) -> list[MetricDraft]:
    """Metrics drafted from the query logs, most-used first; ``status`` narrows them."""
    return await container.metric_drafts.list(status_)


@router.post("/drafts/run", response_model=DraftRun)
async def draft_metrics(body: DraftFrom, principal: Editor, container: Deps) -> DraftRun:
    """Read the source's query log now and draft what's new (the small model names them)."""
    if body.source not in container.settings.sources:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no source {body.source!r} is configured")
    adapter = container.source_pool.get(body.source)
    scope = set_usage_scope(user=principal.subject_id, lane=DRAFTING_LANE)
    try:
        return await container.metric_drafts.run(body.source, adapter)
    finally:
        reset_usage_scope(scope)


@router.post("/drafts/{draft_id}/accept", response_model=Metric)
async def accept_draft(
    draft_id: str,
    body: Acceptance,
    principal: Editor,
    container: Deps,
    tasks: BackgroundTasks,
) -> Metric:
    """Add the drafted metric to its entity, uncertified; its Domain Head certifies it."""
    metric = await container.metric_drafts.accept(
        draft_id, actor=actor(principal), name=body.name, note=body.note
    )
    refresh_cards(container, tasks)
    return metric


@router.post("/drafts/{draft_id}/dismiss", response_model=MetricDraft)
async def dismiss_draft(
    draft_id: str, body: Dismissal, principal: Editor, container: Deps
) -> MetricDraft:
    """Leave the draft out for good: the same aggregate is never drafted again."""
    return await container.metric_drafts.dismiss(draft_id, actor=actor(principal), note=body.note)
