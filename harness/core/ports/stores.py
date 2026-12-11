"""StoreBundle port: the durable stores the app runs on, opened and closed together.

Adapter packages provide a bundle through the ``t2s.stores`` entry-point group; the app picks
one by ``META_DB_ADAPTER``. ``memory`` (in-memory fakes) is built in."""

from typing import Protocol, runtime_checkable

from harness.core.ports.audit import AuditLog
from harness.core.ports.catalog import CatalogStore
from harness.core.ports.events import EventStore
from harness.core.ports.findings import FindingStore
from harness.core.ports.forecasts import ForecastStore
from harness.core.ports.notifications import EventNotifier
from harness.core.ports.skills import SkillStore
from harness.core.ports.users import UserStore

STORES_ENTRY_POINT_GROUP = "t2s.stores"


@runtime_checkable
class StoreBundle(Protocol):
    @property
    def users(self) -> UserStore: ...

    @property
    def catalog(self) -> CatalogStore: ...

    @property
    def audit(self) -> AuditLog: ...

    @property
    def events(self) -> EventStore:
        """The append-only event log behind conversation memory (P3.9)."""
        ...

    @property
    def findings(self) -> FindingStore:
        """The insights store (P7.1)."""
        ...

    @property
    def forecasts(self) -> ForecastStore:
        """Published forecast runs (P8.8)."""
        ...

    @property
    def skills(self) -> SkillStore:
        """The skills registry (P9.1)."""
        ...

    @property
    def notifier(self) -> EventNotifier:
        """Word of new events, from every process (P6.9)."""
        ...

    async def open(self) -> None:
        """Connect and check the stores are ready (e.g. the schema is migrated)."""
        ...

    async def close(self) -> None: ...

    async def ping(self) -> str:
        """One round trip to the store (the Infra page). Returns what answered, e.g. the
        server version; never credentials. Raises when the store can't be reached."""
        ...
