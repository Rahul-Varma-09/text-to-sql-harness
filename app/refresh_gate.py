"""One refresh of what is derived from the semantic store at a time.

Every save (an entity, the vocabulary, a certification) and every ingestion asks for the cards,
the value index and the Cube model to be rebuilt. On a large model a rebuild takes a while and
holds database connections, so requests that overlap must not each start one: ten quick
certifications used to start ten full rebuilds side by side, which took every connection in
the pool and brought the API down.

``RefreshGate.request`` runs the work when nothing is running. A request that arrives while a
run is in progress is folded into one more run after it, so the last change is always picked
up and at most one run is queued however many requests arrive. A request that needs the value
index rebuilt (``values=True``) makes the next run rebuild it; certification doesn't change any
value, so it asks for the cards and the Cube model only.
"""

import asyncio
from collections.abc import Awaitable, Callable

Refresh = Callable[[bool], Awaitable[None]]
"""The work: rebuild what is derived, the value index too when given True."""


class RefreshGate:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._pending = False
        self._values = False
        self.model_changed = False
        """A semantic change came in since the last run started (not just a rebuild): the
        run then drops cached answers too. The run reads and resets it."""

    @property
    def running(self) -> bool:
        return self._lock.locked()

    @property
    def pending(self) -> bool:
        """A request came in during the current run: one more run follows it."""
        return self._pending

    async def request(self, work: Refresh, *, values: bool) -> None:
        """Run ``work`` now, or after the run in progress when there is one. Returns at once
        in that case: the run in progress takes the request over."""
        self._pending = True
        self._values = self._values or values
        if self._lock.locked():
            return
        async with self._lock:
            while self._pending:
                with_values, self._pending, self._values = self._values, False, False
                await work(with_values)
