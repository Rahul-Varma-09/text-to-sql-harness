"""Delivery ports (P7.9): where approved insights leave the harness. A digest goes to people
(``DigestSender``: email in production); a finding becomes a ticket in the team's tracker
(``TicketSink``). Both are reached only by tools that a person approves first (P6.5)."""

from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import Field

from harness.core._base import CoreModel, NonEmptyStr

EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class OutgoingDigest(CoreModel):
    subject: NonEmptyStr
    body: NonEmptyStr
    """Markdown."""
    recipients: tuple[str, ...] = Field(min_length=1)
    reference: NonEmptyStr
    """The approved call it comes from: sending the same reference twice delivers once."""


class Receipt(CoreModel):
    delivery_id: NonEmptyStr
    channel: NonEmptyStr
    """Which adapter delivered it (``outbox``, ``smtp``...)."""
    delivered_at: datetime
    recipients: tuple[str, ...]


class TicketDraft(CoreModel):
    title: NonEmptyStr
    body: NonEmptyStr
    """Markdown."""
    labels: tuple[str, ...] = ()
    priority: Literal["low", "normal", "high"] = "normal"
    assignee: str | None = None
    reference: NonEmptyStr
    """The approved call it comes from: creating the same reference twice makes one ticket."""


class TicketRef(CoreModel):
    ticket_id: NonEmptyStr
    url: str | None = None
    channel: NonEmptyStr
    created_at: datetime


@runtime_checkable
class DigestSender(Protocol):
    async def send(self, digest: OutgoingDigest) -> Receipt:
        """Deliver ``digest`` to its recipients; the same ``reference`` again returns the
        first receipt without sending twice."""
        ...


@runtime_checkable
class TicketSink(Protocol):
    async def create(self, draft: TicketDraft) -> TicketRef:
        """Open a ticket; the same ``reference`` again returns the first ticket."""
        ...
