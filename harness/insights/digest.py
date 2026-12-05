"""Digests (P7.9): the findings worth a person's attention, narrated (P7.8) into one message,
and a single finding written up as a ticket. Building one changes nothing and sends nothing;
``insights.send_digest`` and ``insights.create_ticket`` deliver them, each held until a
person approves (P6.5).

**What goes in a digest** (``select``): open findings (new or accepted), in inbox order (what
is at stake first, P7.1), for one domain or all, at least ``min_impact`` when given, never
one Laya rejected (its evidence didn't hold up), up to ``INSIGHTS_DIGEST_MAX_ITEMS``. Sending
names the exact findings (``finding_ids``), so what is approved is what goes out: the digest
is rebuilt from those findings when the approved call runs.
"""

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from pydantic import JsonValue

from harness.core import (
    AuditEntry,
    AuditLog,
    Clock,
    CoreModel,
    DigestSender,
    Finding,
    FindingQuery,
    FindingStatus,
    HarnessError,
    OutgoingDigest,
    Principal,
    Receipt,
    SemanticModel,
    TicketDraft,
    TicketRef,
    TicketSink,
    VerdictDecision,
)
from harness.insights.narration import Narration, Narrator
from harness.insights.service import InsightsService
from harness.query import Grouping, format_date, format_share, format_value

OPEN = frozenset({FindingStatus.NEW, FindingStatus.ACCEPTED})


class DigestError(HarnessError):
    """A digest or ticket can't be built as asked (an unknown, closed or rejected finding)."""


class DigestItem(CoreModel):
    finding_id: UUID
    kind: str
    category: str
    domain: str
    narration: Narration
    impact: Decimal | None
    """|impact| in INSIGHTS_CURRENCY."""
    confidence: float
    verdict: VerdictDecision | None
    validation: str | None


class Digest(CoreModel):
    title: str
    domain: str | None
    created_at: datetime
    items: tuple[DigestItem, ...]
    money_at_stake: Decimal
    currency: str
    markdown: str

    @property
    def finding_ids(self) -> tuple[UUID, ...]:
        return tuple(i.finding_id for i in self.items)


class DigestBuilder:
    def __init__(
        self,
        insights: InsightsService,
        narrator: Narrator,
        model: Callable[[], Awaitable[SemanticModel]],
        clock: Clock,
        *,
        max_items: int,
        currency: str,
        symbol: str,
        grouping: Grouping,
    ) -> None:
        self._insights = insights
        self._narrator = narrator
        self._model = model
        self._clock = clock
        self.max_items = max_items
        self._currency = currency
        self._symbol = symbol
        self._grouping: Grouping = grouping

    async def select(
        self,
        *,
        domain: str | None = None,
        limit: int | None = None,
        min_impact: Decimal | None = None,
    ) -> list[Finding]:
        """The findings a digest would carry, most at stake first."""
        wanted = min(limit or self.max_items, self.max_items)
        query = FindingQuery(
            domains=frozenset({domain}) if domain else None,
            statuses=OPEN,
            min_impact=min_impact,
            limit=200,
        )
        page = await self._insights.inbox(query)
        kept = [f for f in page.items if not _rejected(f)]
        return kept[:wanted]

    async def preview(
        self,
        *,
        domain: str | None = None,
        limit: int | None = None,
        min_impact: Decimal | None = None,
    ) -> Digest:
        chosen = await self.select(domain=domain, limit=limit, min_impact=min_impact)
        return await self._build(chosen, domain)

    async def build(self, finding_ids: Sequence[UUID], *, domain: str | None = None) -> Digest:
        """The digest of exactly these findings, in the order given."""
        if not finding_ids:
            raise DigestError("a digest needs at least one finding")
        if len(finding_ids) > self.max_items:
            raise DigestError(f"a digest carries at most {self.max_items} findings")
        findings = [await self.deliverable(i) for i in dict.fromkeys(finding_ids)]
        return await self._build(findings, domain)

    async def deliverable(self, finding_id: UUID) -> Finding:
        """The finding, if it may be sent: open and not rejected by Laya."""
        finding = await self._insights.get(finding_id)
        if finding.status not in OPEN:
            raise DigestError(f"finding {finding_id} is {finding.status.value}; it isn't sent")
        if _rejected(finding):
            raise DigestError(f"Laya rejected finding {finding_id}: its evidence didn't hold up")
        return finding

    async def item(self, finding: Finding) -> DigestItem:
        narration = await self._narrator.narrate(finding, await self._model())
        return DigestItem(
            finding_id=finding.id,
            kind=finding.kind.value,
            category=finding.category.value,
            domain=finding.domain,
            narration=narration,
            impact=abs(finding.impact.amount) if finding.impact else None,
            confidence=finding.confidence,
            verdict=finding.verdict.decision if finding.verdict else None,
            validation=finding.validation.status if finding.validation else None,
        )

    async def _build(self, findings: Sequence[Finding], domain: str | None) -> Digest:
        now = self._clock.now()
        items = tuple([await self.item(f) for f in findings])
        money = sum((i.impact for i in items if i.impact is not None), Decimal(0))
        scope = f"{domain.replace('_', ' ')} " if domain else ""
        title = f"Insights digest: {scope}findings for {format_date(now.date())}"
        digest = Digest(
            title=title,
            domain=domain,
            created_at=now,
            items=items,
            money_at_stake=money,
            currency=self._currency,
            markdown="",
        )
        return digest.model_copy(update={"markdown": self.render(digest)})

    def money(self, amount: Decimal) -> str:
        return format_value(
            float(amount), "currency", grouping=self._grouping, currency=self._symbol
        )

    def render(self, digest: Digest) -> str:
        count = len(digest.items)
        lines = [f"# {digest.title}", ""]
        if not count:
            lines.append("Nothing needs attention: no open findings.")
            return "\n".join(lines) + "\n"
        noun = "finding" if count == 1 else "findings"
        stake = (
            f", with an estimated {self.money(digest.money_at_stake)} at stake"
            if digest.money_at_stake
            else ""
        )
        lines += [f"{count} {noun}{stake}.", ""]
        for n, item in enumerate(digest.items, start=1):
            lines += [f"## {n}. {item.narration.headline}", "", *self.section(item), ""]
        return "\n".join(lines).rstrip() + "\n"

    def section(self, item: DigestItem) -> list[str]:
        """One finding's body, as the digest and a ticket write it."""
        n = item.narration
        status = [
            f"Laya: {item.verdict.value}" if item.verdict else "Laya: no verdict yet",
            f"evidence {item.validation}" if item.validation else "evidence not re-checked",
            f"confidence {format_share(item.confidence, grouping=self._grouping)}",
        ]
        lines = [n.what_happened, ""]
        if n.why_it_matters:
            lines += [f"**Why it matters:** {n.why_it_matters}", ""]
        lines += [f"**Next step:** {n.next_step}", "", f"_{' · '.join(status)}_"]
        return lines


def _rejected(finding: Finding) -> bool:
    return finding.verdict is not None and finding.verdict.decision is VerdictDecision.REJECT


# ------------------------------------------------------------------ delivery


class Delivery:
    """Sends a digest and opens tickets. Called only by the approved delivery tools: the
    gateway holds each call until a person approves it (P6.5). Every delivery is audited."""

    def __init__(
        self,
        builder: DigestBuilder,
        sender: DigestSender,
        tickets: TicketSink,
        audit: AuditLog,
        clock: Clock,
        *,
        recipient_domains: Sequence[str] = (),
    ) -> None:
        self.builder = builder
        self.sender = sender
        self.tickets = tickets
        self._audit = audit
        self._clock = clock
        self._domains = tuple(d.lower().lstrip("@") for d in recipient_domains)

    def check_recipients(self, recipients: Sequence[str]) -> None:
        if not self._domains:
            return
        outside = [r for r in recipients if r.rsplit("@", 1)[-1].lower() not in self._domains]
        if outside:
            raise DigestError(
                f"digests go only to {', '.join(self._domains)} addresses: "
                f"{', '.join(outside)} isn't one"
            )

    async def send_digest(
        self,
        finding_ids: Sequence[UUID],
        recipients: Sequence[str],
        *,
        reference: str,
        by: Principal,
        domain: str | None = None,
        note: str = "",
    ) -> tuple[Digest, Receipt]:
        self.check_recipients(recipients)
        digest = await self.builder.build(finding_ids, domain=domain)
        body = f"{note.strip()}\n\n{digest.markdown}" if note.strip() else digest.markdown
        receipt = await self.sender.send(
            OutgoingDigest(
                subject=digest.title,
                body=body,
                recipients=tuple(recipients),
                reference=reference,
            )
        )
        await self._record(
            "insights.digest.sent",
            by,
            receipt.delivery_id,
            {
                "findings": [str(i) for i in digest.finding_ids],
                "recipients": list(receipt.recipients),
                "channel": receipt.channel,
                "money_at_stake": str(digest.money_at_stake),
            },
            note,
        )
        return digest, receipt

    async def create_ticket(
        self,
        finding_id: UUID,
        *,
        reference: str,
        by: Principal,
        priority: Literal["low", "normal", "high"] = "normal",
        assignee: str | None = None,
        note: str = "",
    ) -> tuple[DigestItem, TicketRef]:
        finding = await self.builder.deliverable(finding_id)
        item = await self.builder.item(finding)
        lines = [*(([note.strip(), ""]) if note.strip() else []), *self.builder.section(item)]
        if finding.impact is not None:
            lines += ["", f"Estimated impact: {self.builder.money(abs(finding.impact.amount))}"]
        lines += ["", f"Finding: {finding.id} ({finding.detector}, {finding.detector_version})"]
        ticket = await self.tickets.create(
            TicketDraft(
                title=item.narration.headline,
                body="\n".join(lines) + "\n",
                labels=("insights", finding.domain, finding.kind.value, finding.category.value),
                priority=priority,
                assignee=assignee,
                reference=reference,
            )
        )
        await self._record(
            "insights.ticket.created",
            by,
            str(finding.id),
            {"ticket": ticket.ticket_id, "channel": ticket.channel, "priority": priority},
            note,
        )
        return item, ticket

    async def _record(
        self, action: str, by: Principal, subject: str, details: dict[str, JsonValue], note: str
    ) -> None:
        await self._audit.record(
            AuditEntry(
                entry_id=uuid4().hex,
                at=self._clock.now(),
                actor=f"{by.kind.value}:{by.subject_id}",
                action=action,
                subject=subject,
                details=details,
                note=note,
            )
        )
