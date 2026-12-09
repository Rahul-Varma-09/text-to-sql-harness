"""Progress of a long rebuild, for a progress bar: units of work announced up front, counted
as they finish.

A rebuild first works out everything it will embed and announces it all (``expect``), then
embeds in batches of ``EMBED_BATCH`` and counts each batch (``advance``), so the share done
only goes up. ``stage`` says what is happening now, in words a person reads.
"""

from collections.abc import Awaitable, Callable, Sequence

from harness.core import VectorDocument

EMBED_BATCH = 32
"""Documents embedded per call while a rebuild reports progress: small enough for the bar to
move steadily, large enough that batching costs little."""


class Progress:
    def __init__(self) -> None:
        self.stage = ""
        self.total = 0
        self.done = 0

    def at(self, stage: str) -> None:
        self.stage = stage

    def expect(self, units: int) -> None:
        self.total += max(units, 0)

    def advance(self, units: int = 1) -> None:
        self.done = min(self.done + max(units, 0), self.total)

    @property
    def fraction(self) -> float:
        """0..1; 0 until there is anything to do."""
        return self.done / self.total if self.total else 0.0


async def upsert_in_batches(
    upsert: Callable[[Sequence[VectorDocument]], Awaitable[None]],
    documents: Sequence[VectorDocument],
    progress: Progress | None,
) -> None:
    """Upsert ``documents``: at once without ``progress``, else in batches counted as done."""
    if progress is None or not documents:
        await upsert(documents)  # an empty upsert still makes sure the collection exists
        return
    for start in range(0, len(documents), EMBED_BATCH):
        batch = documents[start : start + EMBED_BATCH]
        await upsert(batch)
        progress.advance(len(batch))
