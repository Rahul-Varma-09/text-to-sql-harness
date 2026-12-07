"""Insights at ROUTE_INSIGHTS (P7.11): the inbox of findings, a finding in full (evidence,
Laya's verdict, the evidence check, a narration), people's calls on them, the digest preview
and its sending, tickets, Laya's thresholds per domain, and growth advice (P9.5).

Everyone signed in reads findings. Accepting, dismissing and re-checking are for analysts,
admins and the Domain Head of the finding's domain. Sending a digest or opening a ticket goes
through the governed tools (``insights.send_digest``, ``insights.create_ticket``) as the
caller, so each is held until an approver approves it. Thresholds: everyone reads them; only
a domain's Domain Head changes them (the service refuses anyone else). Growth advice is for
the same people who may send a digest: the Growth Advisor agent reads the open opportunities
for them, checks them, and answers with suggestions that each carry a test design.
"""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from app.container import Container
from app.dependencies import CurrentPrincipal, get_container, require_roles
from harness.agents import GrowthAdvice, advice_or_note
from harness.core import (
    EMAIL,
    AccessDeniedError,
    Disposition,
    Evidence,
    Finding,
    FindingCategory,
    FindingKind,
    FindingQuery,
    FindingStatus,
    Principal,
    Role,
    Validation,
    Verdict,
    VerdictDecision,
)
from harness.governance import INSIGHT_SENDERS, Decision
from harness.insights import Digest, Narration, Thresholds

router = APIRouter(tags=["insights"])
Deps = Annotated[Container, Depends(get_container)]
Sender = Annotated[Principal, Depends(require_roles(*INSIGHT_SENDERS))]
MAX_PAGE = 200
DECIDERS = frozenset({Role.ANALYST, Role.ADMIN})
"""Besides the Domain Head of the finding's domain."""


# ------------------------------------------------------------------ views


class ImpactView(BaseModel):
    amount: float
    currency: str
    basis: str


class FindingSummary(BaseModel):
    id: UUID
    kind: FindingKind
    category: FindingCategory
    domain: str
    title: str
    summary: str
    segment: dict[str, JsonValue]
    impact: ImpactView | None
    confidence: float
    verdict: VerdictDecision | None
    validation: str | None
    """The evidence's latest re-run: verified, mismatch, unverifiable, failed; none yet."""
    status: FindingStatus
    detected_at: AwareDatetime
    first_seen_at: AwareDatetime | None
    times_seen: int


class FindingPageView(BaseModel):
    total: int
    items: list[FindingSummary]


class FindingDetail(FindingSummary):
    metrics: list[str]
    detector: str
    detector_version: str
    key: str
    evidence: list[Evidence]
    verdict_detail: Verdict | None
    validation_detail: Validation | None
    disposition: Disposition | None
    can_decide: bool
    """Whether the caller may accept, dismiss or re-check it."""
    can_send: bool
    """Whether the caller may put it in a digest or a ticket (each still approved)."""


class NoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=2000)


def _summary(f: Finding) -> dict[str, object]:
    return {
        "id": f.id,
        "kind": f.kind,
        "category": f.category,
        "domain": f.domain,
        "title": f.title,
        "summary": f.summary,
        "segment": dict(f.segment),
        "impact": ImpactView(
            amount=float(f.impact.amount), currency=f.impact.currency, basis=f.impact.basis
        )
        if f.impact
        else None,
        "confidence": f.confidence,
        "verdict": f.verdict.decision if f.verdict else None,
        "validation": f.validation.status if f.validation else None,
        "status": f.status,
        "detected_at": f.detected_at,
        "first_seen_at": f.first_seen_at,
        "times_seen": f.times_seen,
    }


def may_decide(me: Principal, finding: Finding) -> bool:
    return bool(me.roles & DECIDERS) or (me.has_role(Role.DOMAIN_HEAD) and me.heads(finding.domain))


def _detail(f: Finding, me: Principal) -> FindingDetail:
    return FindingDetail(
        **_summary(f),  # type: ignore[arg-type]
        metrics=list(f.metrics),
        detector=f.detector,
        detector_version=f.detector_version,
        key=f.key,
        evidence=list(f.evidence),
        verdict_detail=f.verdict,
        validation_detail=f.validation,
        disposition=f.disposition,
        can_decide=may_decide(me, f),
        can_send=bool(me.roles & INSIGHT_SENDERS),
    )


async def _decider(finding_id: UUID, me: Principal, container: Container) -> Finding:
    finding = await container.insights.get(finding_id)
    if not may_decide(me, finding):
        raise AccessDeniedError(
            f"only analysts, admins and the {finding.domain} Domain Head decide this finding"
        )
    return finding


# ------------------------------------------------------------------ findings


@router.get("/findings", response_model=FindingPageView)
async def findings(
    _: CurrentPrincipal,
    container: Deps,
    category: FindingCategory | None = None,
    kind: FindingKind | None = None,
    domain: str | None = None,
    status: Annotated[list[FindingStatus] | None, Query()] = None,
    verdict: Literal["approve", "hold", "reject", "none"] | None = None,
    min_impact: Annotated[Decimal | None, Query(ge=0)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> FindingPageView:
    """The inbox, most at stake first (money, then confidence and freshness)."""
    query = FindingQuery(
        category=category,
        kind=kind,
        domains=frozenset({domain}) if domain else None,
        statuses=frozenset(status) if status else None,
        verdict=VerdictDecision(verdict) if verdict and verdict != "none" else None,
        no_verdict=verdict == "none",
        min_impact=min_impact,
        limit=limit,
        offset=offset,
    )
    page = await container.insights.inbox(query)
    return FindingPageView(
        total=page.total,
        items=[FindingSummary(**_summary(f)) for f in page.items],  # type: ignore[arg-type]
    )


@router.get("/findings/{finding_id}", response_model=FindingDetail)
async def finding(finding_id: UUID, me: CurrentPrincipal, container: Deps) -> FindingDetail:
    return _detail(await container.insights.get(finding_id), me)


@router.get("/findings/{finding_id}/narration", response_model=Narration)
async def narration(finding_id: UUID, _: CurrentPrincipal, container: Deps) -> Narration:
    """What happened, why it matters and a next step, in words (the model, numbers checked;
    the template when it can't)."""
    found = await container.insights.get(finding_id)
    return await container.narrator.narrate(found, await container.semantic.model())


@router.post("/findings/{finding_id}/accept", response_model=FindingDetail)
async def accept(
    finding_id: UUID, body: NoteBody, me: CurrentPrincipal, container: Deps
) -> FindingDetail:
    await _decider(finding_id, me, container)
    return _detail(await container.insights.accept(finding_id, me, body.note), me)


@router.post("/findings/{finding_id}/dismiss", response_model=FindingDetail)
async def dismiss(
    finding_id: UUID, body: NoteBody, me: CurrentPrincipal, container: Deps
) -> FindingDetail:
    await _decider(finding_id, me, container)
    return _detail(await container.insights.dismiss(finding_id, me, body.note), me)


@router.post("/findings/{finding_id}/recheck", response_model=FindingDetail)
async def recheck(finding_id: UUID, me: CurrentPrincipal, container: Deps) -> FindingDetail:
    """Re-run the evidence now and have Laya judge it again."""
    await _decider(finding_id, me, container)
    await container.evidence_validator.validate(finding_id)
    return _detail(await container.laya.review(finding_id), me)


# ------------------------------------------------------------------ delivery


class DigestItemView(BaseModel):
    finding_id: UUID
    kind: str
    category: str
    domain: str
    narration: Narration
    impact: float | None
    confidence: float
    verdict: VerdictDecision | None
    validation: str | None


class DigestView(BaseModel):
    title: str
    domain: str | None
    created_at: AwareDatetime
    items: list[DigestItemView]
    money_at_stake: float
    currency: str
    markdown: str


def _digest(d: Digest) -> DigestView:
    return DigestView(
        title=d.title,
        domain=d.domain,
        created_at=d.created_at,
        items=[
            DigestItemView(
                **i.model_dump(exclude={"impact"}),
                impact=float(i.impact) if i.impact is not None else None,
            )
            for i in d.items
        ],
        money_at_stake=float(d.money_at_stake),
        currency=d.currency,
        markdown=d.markdown,
    )


class SendBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    finding_ids: list[UUID] = Field(min_length=1, max_length=50)
    recipients: list[Annotated[str, Field(pattern=EMAIL)]] = Field(min_length=1, max_length=20)
    domain: str | None = None
    note: str = Field(default="", max_length=1000)


class TicketBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priority: Literal["low", "normal", "high"] = "normal"
    assignee: str | None = Field(default=None, max_length=200)
    note: str = Field(default="", max_length=1000)


class CallView(BaseModel):
    """What the governed call did: almost always ``held`` with an approval to wait for."""

    decision: Decision
    reason: str
    message: str
    approval_id: str | None
    output: dict[str, JsonValue] | None


async def _call(
    container: Container, me: Principal, tool: str, arguments: dict[str, object]
) -> CallView:
    spec = container.capabilities.get(tool).spec
    issued = await container.tool_tokens.issue(
        me, frozenset({tool}), budget_units=spec.budget_units, by=me
    )
    result = await container.gateway.call(issued.token, tool, arguments)
    return CallView(
        decision=result.decision,
        reason=result.reason.value,
        message=result.message,
        approval_id=result.approval_id,
        output=result.output,
    )


@router.get("/digest", response_model=DigestView)
async def digest(
    _: Sender,
    container: Deps,
    domain: str | None = None,
    limit: Annotated[int | None, Query(ge=1, le=50)] = None,
    min_impact: Annotated[Decimal | None, Query(ge=0)] = None,
) -> DigestView:
    """The digest that would go out now; building it sends nothing."""
    return _digest(
        await container.digests.preview(domain=domain, limit=limit, min_impact=min_impact)
    )


@router.post("/digest/send", response_model=CallView)
async def send_digest(body: SendBody, me: Sender, container: Deps) -> CallView:
    """Ask for exactly these findings to be sent: held until an approver approves."""
    return await _call(
        container,
        me,
        "insights.send_digest",
        {
            "finding_ids": [str(i) for i in body.finding_ids],
            "recipients": body.recipients,
            "domain": body.domain,
            "note": body.note,
        },
    )


@router.post("/findings/{finding_id}/ticket", response_model=CallView)
async def ticket(finding_id: UUID, body: TicketBody, me: Sender, container: Deps) -> CallView:
    """Ask for a ticket for this finding: held until an approver approves."""
    return await _call(
        container,
        me,
        "insights.create_ticket",
        {"finding_id": str(finding_id), **body.model_dump()},
    )


# ------------------------------------------------------------------ Laya's thresholds


class RuleView(BaseModel):
    id: str
    verdict: VerdictDecision
    reason: str
    when: dict[str, JsonValue]


class DomainThresholds(BaseModel):
    domain: str
    thresholds: Thresholds
    overridden: list[str]
    """Which of them the Domain Head set; the rest are the defaults."""
    can_edit: bool


class ThresholdsView(BaseModel):
    defaults: Thresholds
    domains: list[DomainThresholds]
    rules_version: str
    rules: list[RuleView]


class ThresholdBody(BaseModel):
    """Values to override; null clears one back to the default."""

    model_config = ConfigDict(extra="forbid")
    min_sample: int | None = Field(default=None, ge=0)
    max_freshness_h: float | None = Field(default=None, gt=0)
    min_confidence: float | None = Field(default=None, ge=0, le=1)
    note: str = Field(default="", max_length=2000)


async def _domains(container: Container) -> list[str]:
    model = await container.semantic.model()
    known = {e.domain for e in model.entities} | set(await container.laya_thresholds.overrides())
    return sorted(known)


async def _thresholds(container: Container, me: Principal) -> ThresholdsView:
    overrides = await container.laya_thresholds.overrides()
    rules = container.laya.rules
    return ThresholdsView(
        defaults=container.laya_thresholds.defaults,
        domains=[
            DomainThresholds(
                domain=d,
                thresholds=await container.laya_thresholds.for_domain(d),
                overridden=sorted(overrides.get(d, {})),
                can_edit=me.has_role(Role.DOMAIN_HEAD) and me.heads(d),
            )
            for d in await _domains(container)
        ],
        rules_version=rules.version,
        rules=[
            RuleView(
                id=r.id,
                verdict=r.verdict,
                reason=r.reason,
                when=r.model_dump(mode="json", exclude_none=True)["when"],
            )
            for r in rules.rules
        ],
    )


@router.get("/thresholds", response_model=ThresholdsView)
async def thresholds(me: CurrentPrincipal, container: Deps) -> ThresholdsView:
    """Laya's defaults, each domain's thresholds in force, and the rules that use them."""
    return await _thresholds(container, me)


@router.put("/thresholds/{domain}", response_model=ThresholdsView)
async def set_thresholds(
    domain: str, body: ThresholdBody, me: CurrentPrincipal, container: Deps
) -> ThresholdsView:
    """Only that domain's Domain Head; audited with the values before and after."""
    changes = body.model_dump(exclude={"note"}, exclude_unset=True)
    await container.laya_thresholds.set(domain, changes, me, body.note)
    return await _thresholds(container, me)


@router.delete("/thresholds/{domain}", response_model=ThresholdsView)
async def reset_thresholds(domain: str, me: CurrentPrincipal, container: Deps) -> ThresholdsView:
    await container.laya_thresholds.reset(domain, me)
    return await _thresholds(container, me)


# ------------------------------------------------------------------ growth advice (P9.5)


class AdviceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str | None = Field(default=None, max_length=100)
    """Only this domain's opportunities; none: every domain the caller sees."""
    focus: str = Field(default="", max_length=500)
    """What to look at first, in the caller's words (e.g. "basket size in Pune")."""


class AdviceView(BaseModel):
    status: Literal["answered", "partial", "failed"]
    task_id: str | None
    advice: GrowthAdvice | None
    """None only when the task failed; every suggestion carries a complete test design."""
    stopped: str | None
    steps: int
    tools: list[str]
    skill: str | None
    message: str


def advice_task(domain: str | None, focus: str) -> str:
    where = f" in the {domain} domain" if domain else ""
    ask = f"Suggest up to three growth actions to test{where}, from the open opportunities."
    return f"{ask} Focus: {focus}" if focus.strip() else ask


@router.post("/advice", response_model=AdviceView)
async def advice(body: AdviceBody, me: Sender, container: Deps) -> AdviceView:
    """Ask the Growth Advisor for growth actions to test; it runs as an agent acting for the
    caller, with their rights, and answers when it is done."""
    task = advice_task(body.domain, body.focus)
    task_id: str | None = None
    async for update in container.growth_advisor.investigate(task, me, f"advice-{uuid4()}"):
        task_id = update.task_id
        if update.kind == "failed":
            return AdviceView(
                status="failed",
                task_id=task_id,
                advice=None,
                stopped=None,
                steps=0,
                tools=[],
                skill=None,
                message=update.text,
            )
        if update.kind == "finished":
            return AdviceView(
                status="partial" if update.partial else "answered",
                task_id=task_id,
                advice=advice_or_note(update.text),
                stopped=update.stopped,
                steps=update.steps,
                tools=list(update.tools),
                skill=update.skill,
                message=f"stopped early: {update.stopped}" if update.partial else "",
            )
    return AdviceView(
        status="failed",
        task_id=task_id,
        advice=None,
        stopped=None,
        steps=0,
        tools=[],
        skill=None,
        message="the advisor ended without an answer",
    )
