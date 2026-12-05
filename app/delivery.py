"""Delivery adapters (P7.9) for approved digests and tickets: ``outbox`` writes each one as a
JSON file (``<DELIVERY_OUTBOX_DIR>/digests/<reference>.json``, ``tickets/...``) for dev and
test, where nothing should reach a real inbox or tracker; ``memory`` keeps them in the
process. The same reference twice delivers once: the second call returns the first receipt.
Email (SMTP) and tracker (Jira and the like) adapters arrive when a team picks theirs."""

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from harness.core import (
    Clock,
    DigestSender,
    InMemoryDigestSender,
    InMemoryTicketSink,
    OutgoingDigest,
    Receipt,
    TicketDraft,
    TicketRef,
    TicketSink,
)

if TYPE_CHECKING:
    from harness.config import DeliverySettings

CHANNEL = "outbox"


def _safe(reference: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in reference)


class OutboxDigestSender:
    def __init__(self, directory: Path, clock: Clock) -> None:
        self._dir = directory / "digests"
        self._clock = clock

    async def send(self, digest: OutgoingDigest) -> Receipt:
        path = self._dir / f"{_safe(digest.reference)}.json"
        if path.is_file():
            return Receipt.model_validate(json.loads(path.read_text("utf-8"))["receipt"])
        receipt = Receipt(
            delivery_id=f"{CHANNEL}-{_safe(digest.reference)}",
            channel=CHANNEL,
            delivered_at=self._clock.now(),
            recipients=digest.recipients,
        )
        body = {
            "receipt": receipt.model_dump(mode="json"),
            "digest": digest.model_dump(mode="json"),
        }
        await asyncio.to_thread(_write, path, body)
        return receipt


class OutboxTicketSink:
    def __init__(self, directory: Path, clock: Clock) -> None:
        self._dir = directory / "tickets"
        self._clock = clock

    async def create(self, draft: TicketDraft) -> TicketRef:
        path = self._dir / f"{_safe(draft.reference)}.json"
        if path.is_file():
            return TicketRef.model_validate(json.loads(path.read_text("utf-8"))["ticket"])
        ref = TicketRef(
            ticket_id=f"OUTBOX-{_safe(draft.reference)}",
            url=path.resolve().as_uri(),
            channel=CHANNEL,
            created_at=self._clock.now(),
        )
        body = {"ticket": ref.model_dump(mode="json"), "draft": draft.model_dump(mode="json")}
        await asyncio.to_thread(_write, path, body)
        return ref


def _write(path: Path, body: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_delivery(settings: DeliverySettings, clock: Clock) -> tuple[DigestSender, TicketSink]:
    if settings.adapter == "outbox":
        directory = Path(settings.outbox_dir)
        return OutboxDigestSender(directory, clock), OutboxTicketSink(directory, clock)
    return InMemoryDigestSender(clock), InMemoryTicketSink(clock)
