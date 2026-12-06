"""Delivery (P7.9): digests built from open findings, and ``send_digest`` / ``create_ticket``
held at the gateway until a person approves; nothing leaves before, and a rejected call
never leaves. Over the real container (scripted model, memory stores and delivery)."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from app.container import Container, build_container
from app.delivery import OutboxDigestSender, OutboxTicketSink
from harness.config import Settings
from harness.core import (
    FakeClock,
    FakeLlmClient,
    Finding,
    FindingStatus,
    InMemoryDigestSender,
    InMemoryTicketSink,
    OutgoingDigest,
    Principal,
    PrincipalKind,
    Role,
    TicketDraft,
    VerdictDecision,
)
from harness.governance import ApprovalStatus, Decision, Reason
from harness.insights import DigestError
from harness.insights.narration import PURPOSE
from harness.observability import Telemetry
from harness.query import format_date
from testkit.narration import BILLING, NOW, PEER

PLAIN = json.dumps(
    {
        "headline": "Worth a look this week.",
        "what_happened": "It moved against what was expected.",
        "why_it_matters": "There is an estimated amount at stake.",
        "next_step": "Check it with the owning team.",
    }
)


def person(name: str, *roles: Role) -> Principal:
    return Principal(
        subject_id=f"u-{name}",
        kind=PrincipalKind.USER,
        display_name=name.title(),
        roles=frozenset(roles),
        db_role="harness_ro",
    )


ASHA = person("asha", Role.ANALYST)
RAVI = person("ravi", Role.APPROVER)
VIK = person("vik", Role.VIEWER)


class Rig:
    def __init__(self, settings: Settings, telemetry: Telemetry) -> None:
        self.llm = FakeLlmClient({PURPOSE: PLAIN})
        self.container: Container = build_container(settings, telemetry=telemetry, llm=self.llm)

    @property
    def sent(self) -> list[OutgoingDigest]:
        sender = self.container.delivery.sender
        assert isinstance(sender, InMemoryDigestSender)
        return sender.sent

    @property
    def tickets(self) -> list[TicketDraft]:
        sink = self.container.delivery.tickets
        assert isinstance(sink, InMemoryTicketSink)
        return sink.created

    async def record(self, *findings: Finding) -> list[Finding]:
        return [await self.container.insights.record(f) for f in findings]

    async def call(self, who: Principal, tool: str, arguments: dict[str, Any]) -> Any:
        issued = await self.container.tool_tokens.issue(
            who, frozenset({"insights.*"}), budget_units=50, by=who
        )
        return await self.container.gateway.call(issued.token, tool, arguments)


@pytest.fixture
async def rig(settings: Settings, telemetry: Telemetry) -> Rig:
    rig = Rig(settings, telemetry)
    await rig.container.stores.open()
    return rig


def ids(*findings: Finding) -> list[str]:
    return [str(f.id) for f in findings]


# ------------------------------------------------------------------ held until approved


async def test_a_digest_is_held_until_a_person_approves_it(rig: Rig) -> None:
    peer, billing = await rig.record(PEER, BILLING)
    held = await rig.call(
        ASHA,
        "insights.send_digest",
        {
            "finding_ids": ids(peer, billing),
            "recipients": ["sales-head@example.com"],
            "note": "Weekly.",
        },
    )
    assert (held.decision, held.reason) == (Decision.HELD, Reason.APPROVAL_REQUIRED)
    assert rig.sent == []  # nothing leaves before approval
    approval = await rig.container.approvals.get(held.approval_id)
    assert approval.status is ApprovalStatus.PENDING
    verdict = approval.verdict  # Laya's advice for the approver
    assert verdict is not None
    assert (verdict.reviewer, verdict.outcome) == ("laya", VerdictDecision.HOLD)
    assert verdict.summary == "2 finding(s): 2 hold"
    assert "small-sample" in verdict.rules
    assert any(r.startswith("Hyderabad lags its peers") for r in verdict.reasons)

    done = await rig.container.gateway.approve(held.approval_id, RAVI, "go")
    assert done.decision is Decision.ALLOWED
    (sent,) = rig.sent
    assert sent.recipients == ("sales-head@example.com",)
    assert sent.subject.startswith("Insights digest: findings for ")
    assert sent.body.startswith("Weekly.\n\n# Insights digest")
    assert sent.body.count("## ") == 2
    assert done.output is not None
    assert done.output["finding_ids"] == ids(peer, billing)
    assert (await rig.container.approvals.get(held.approval_id)).status is ApprovalStatus.EXECUTED
    (entry,) = await rig.container.stores.audit.entries(action_prefix="insights.digest.sent")
    assert entry.actor == "user:u-asha"  # it runs as the caller
    assert entry.details["findings"] == ids(peer, billing)


async def test_a_rejected_call_sends_nothing(rig: Rig) -> None:
    (peer,) = await rig.record(PEER)
    held = await rig.call(
        ASHA, "insights.send_digest", {"finding_ids": ids(peer), "recipients": ["a@example.com"]}
    )
    await rig.container.approvals.reject(held.approval_id, RAVI, "not this week")
    assert (await rig.container.approvals.get(held.approval_id)).status is ApprovalStatus.REJECTED
    assert rig.sent == []


async def test_a_ticket_is_held_then_opened(rig: Rig) -> None:
    (billing,) = await rig.record(BILLING)
    held = await rig.call(
        ASHA,
        "insights.create_ticket",
        {"finding_id": str(billing.id), "priority": "high", "assignee": "jaipur-billing"},
    )
    assert held.decision is Decision.HELD
    assert rig.tickets == []
    done = await rig.container.gateway.approve(held.approval_id, RAVI)
    assert done.decision is Decision.ALLOWED
    (ticket,) = rig.tickets
    assert ticket.title == "Worth a look this week."
    assert (ticket.priority, ticket.assignee) == ("high", "jaipur-billing")
    assert ticket.labels == ("insights", "operations", "invariant_violation", "mistake")
    assert "Estimated impact: ₹2,717.44" in ticket.body
    assert f"Finding: {billing.id}" in ticket.body
    assert "_Laya: hold · evidence verified · confidence 90.0%_" in ticket.body
    (entry,) = await rig.container.stores.audit.entries(action_prefix="insights.ticket.created")
    assert entry.subject == str(billing.id)


async def test_who_may_ask(rig: Rig) -> None:
    (peer,) = await rig.record(PEER)
    refused = await rig.call(
        VIK, "insights.send_digest", {"finding_ids": ids(peer), "recipients": ["a@example.com"]}
    )
    assert refused.decision is Decision.DENIED
    assert refused.reason is Reason.ROLE_DENIED
    bad = await rig.call(
        ASHA, "insights.send_digest", {"finding_ids": ids(peer), "recipients": ["not-an-email"]}
    )
    assert bad.reason is Reason.INVALID_ARGUMENTS


async def test_a_finding_rejected_or_closed_meanwhile_isnt_sent(rig: Rig) -> None:
    (peer,) = await rig.record(PEER)
    held = await rig.call(
        ASHA, "insights.send_digest", {"finding_ids": ids(peer), "recipients": ["a@example.com"]}
    )
    await rig.container.insights.dismiss(peer.id, RAVI, "known")
    done = await rig.container.gateway.approve(held.approval_id, RAVI)
    assert (done.decision, done.reason) == (Decision.FAILED, Reason.TOOL_FAILED)
    assert "is dismissed; it isn't sent" in done.message
    assert rig.sent == []


# ------------------------------------------------------------------ the digest


async def test_the_preview_picks_open_findings_most_at_stake_first(rig: Rig) -> None:
    rejected = PEER.model_copy(
        update={
            "id": uuid4(),
            "key": "other",
            "title": "A finding Laya rejected",
            "verdict": PEER.verdict.model_copy(update={"decision": VerdictDecision.REJECT}),  # type: ignore[union-attr]
        }
    )
    peer, billing, _ = await rig.record(PEER, BILLING, rejected)
    out = await rig.call(ASHA, "insights.preview_digest", {})
    assert out.decision is Decision.ALLOWED  # reading runs at once
    assert out.output["finding_ids"] == ids(peer, billing)  # 1.1 lakh before 2,717; no reject
    assert out.output["money_at_stake"] == pytest.approx(111723.12 + 2717.44)
    assert out.output["items"][0]["verdict"] == "hold"
    assert rig.sent == []
    sales = await rig.call(ASHA, "insights.preview_digest", {"domain": "sales"})
    assert sales.output["finding_ids"] == ids(peer)
    one = await rig.call(ASHA, "insights.preview_digest", {"limit": 1})
    assert one.output["finding_ids"] == ids(peer)
    big = await rig.call(ASHA, "insights.preview_digest", {"min_impact": 5000})
    assert big.output["finding_ids"] == ids(peer)


async def test_the_digest_reads_well(rig: Rig) -> None:
    peer, billing = await rig.record(PEER, BILLING)
    digest = await rig.container.digests.build([peer.id, billing.id], domain="sales")
    lines = digest.markdown.splitlines()
    today = format_date(rig.container.clock.now().date())
    assert lines[0] == f"# Insights digest: sales findings for {today}"
    assert lines[2] == "2 findings, with an estimated ₹114,440.56 at stake."
    assert "## 1. Worth a look this week." in lines
    assert "**Next step:** Check it with the owning team." in lines
    empty = await rig.container.digests.preview(domain="nothing_here")
    assert empty.markdown.endswith("Nothing needs attention: no open findings.\n")


async def test_what_a_digest_refuses(rig: Rig) -> None:
    (peer,) = await rig.record(PEER)
    builder = rig.container.digests
    with pytest.raises(DigestError, match="at least one"):
        await builder.build([])
    with pytest.raises(DigestError, match="at most 10"):
        await builder.build([uuid4() for _ in range(11)])
    accepted = await rig.container.insights.accept(peer.id, RAVI)
    assert accepted.status is FindingStatus.ACCEPTED
    assert (await builder.build([peer.id])).finding_ids == (peer.id,)  # accepted is still open


async def test_recipients_outside_the_allowed_domains_are_refused(rig: Rig) -> None:
    (peer,) = await rig.record(PEER)
    delivery = rig.container.delivery
    delivery._domains = ("example.com",)
    with pytest.raises(DigestError, match="isn't one"):
        await delivery.send_digest([peer.id], ["x@gmail.com"], reference="r", by=ASHA)
    _, receipt = await delivery.send_digest([peer.id], ["X@Example.com"], reference="r", by=ASHA)
    again, twice = await delivery.send_digest([peer.id], ["X@Example.com"], reference="r", by=ASHA)
    assert twice == receipt  # the same reference delivers once
    assert len(rig.sent) == 1
    assert again.finding_ids == (peer.id,)


# ------------------------------------------------------------------ the outbox


async def test_the_outbox_writes_each_delivery_once(tmp_path: Path) -> None:
    clock = FakeClock(NOW)
    sender, sink = OutboxDigestSender(tmp_path, clock), OutboxTicketSink(tmp_path, clock)
    digest = OutgoingDigest(
        subject="S", body="B", recipients=("a@example.com",), reference="call-1"
    )
    first = await sender.send(digest)
    clock.advance(timedelta(hours=1))
    assert await sender.send(digest) == first
    stored = json.loads((tmp_path / "digests" / "call-1.json").read_text())
    assert stored["digest"]["subject"] == "S"
    draft = TicketDraft(title="T", body="B", reference="call/2")
    ticket = await sink.create(draft)
    assert ticket.ticket_id == "OUTBOX-call_2"
    assert ticket.url is not None
    assert ticket.url.endswith("tickets/call_2.json")
    assert await sink.create(draft) == ticket
