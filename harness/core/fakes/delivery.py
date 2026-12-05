"""In-memory DigestSender and TicketSink: what was delivered, kept for assertions."""

from harness.core.ports.clock import Clock
from harness.core.ports.delivery import OutgoingDigest, Receipt, TicketDraft, TicketRef


class InMemoryDigestSender:
    def __init__(self, clock: Clock, channel: str = "memory") -> None:
        self._clock = clock
        self._channel = channel
        self.sent: list[OutgoingDigest] = []
        self._receipts: dict[str, Receipt] = {}

    async def send(self, digest: OutgoingDigest) -> Receipt:
        known = self._receipts.get(digest.reference)
        if known is not None:
            return known
        self.sent.append(digest)
        receipt = Receipt(
            delivery_id=f"{self._channel}-{len(self.sent)}",
            channel=self._channel,
            delivered_at=self._clock.now(),
            recipients=digest.recipients,
        )
        self._receipts[digest.reference] = receipt
        return receipt


class InMemoryTicketSink:
    def __init__(self, clock: Clock, channel: str = "memory") -> None:
        self._clock = clock
        self._channel = channel
        self.created: list[TicketDraft] = []
        self._tickets: dict[str, TicketRef] = {}

    async def create(self, draft: TicketDraft) -> TicketRef:
        known = self._tickets.get(draft.reference)
        if known is not None:
            return known
        self.created.append(draft)
        ref = TicketRef(
            ticket_id=f"T-{len(self.created)}",
            channel=self._channel,
            created_at=self._clock.now(),
        )
        self._tickets[draft.reference] = ref
        return ref
