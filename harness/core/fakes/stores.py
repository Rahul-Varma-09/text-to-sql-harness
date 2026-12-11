"""In-memory StoreBundle."""

from harness.core.fakes.audit import InMemoryAuditLog
from harness.core.fakes.catalog import InMemoryCatalogStore
from harness.core.fakes.events import InMemoryEventStore
from harness.core.fakes.findings import InMemoryFindingStore
from harness.core.fakes.forecasts import InMemoryForecastStore
from harness.core.fakes.skills import InMemorySkillStore
from harness.core.fakes.users import InMemoryUserStore
from harness.core.ports.audit import AuditLog
from harness.core.ports.catalog import CatalogStore
from harness.core.ports.events import EventStore
from harness.core.ports.findings import FindingStore
from harness.core.ports.forecasts import ForecastStore
from harness.core.ports.notifications import EventNotifier
from harness.core.ports.skills import SkillStore
from harness.core.ports.users import UserStore


class InMemoryStores:
    """Everything lives in this process and is lost when it stops."""

    def __init__(self) -> None:
        self._users = InMemoryUserStore()
        self._catalog = InMemoryCatalogStore()
        self._audit = InMemoryAuditLog()
        self._events = InMemoryEventStore()
        self._findings = InMemoryFindingStore()
        self._forecasts = InMemoryForecastStore()
        self._skills = InMemorySkillStore()

    @property
    def users(self) -> UserStore:
        return self._users

    @property
    def catalog(self) -> CatalogStore:
        return self._catalog

    @property
    def audit(self) -> AuditLog:
        return self._audit

    @property
    def events(self) -> EventStore:
        return self._events

    @property
    def findings(self) -> FindingStore:
        return self._findings

    @property
    def forecasts(self) -> ForecastStore:
        return self._forecasts

    @property
    def skills(self) -> SkillStore:
        return self._skills

    @property
    def notifier(self) -> EventNotifier:
        return self._events

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def ping(self) -> str:
        return "in memory (lost on restart)"
