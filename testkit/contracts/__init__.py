"""One contract suite per port. Every implementation, fake or real, must pass its suite.

Use it by subclassing and overriding the implementation fixture::

    class TestInMemoryEventStore(EventStoreContract):
        @pytest.fixture
        def store(self) -> EventStore:
            return InMemoryEventStore()

The fake variant runs in T2 (``tests/contract``); real adapters rerun the same suite in T3.
"""

from testkit.contracts.audit import AuditLogContract
from testkit.contracts.cache import CacheStoreContract
from testkit.contracts.catalog import CatalogStoreContract
from testkit.contracts.clock import ClockContract
from testkit.contracts.compiler import QueryCompilerContract
from testkit.contracts.events import EventStoreContract
from testkit.contracts.findings import FindingStoreContract
from testkit.contracts.forecasts import ForecastStoreContract
from testkit.contracts.llm import LlmClientContract
from testkit.contracts.memory import SessionMemoryContract
from testkit.contracts.notifier import EventNotifierContract
from testkit.contracts.orchestrator import OrchestratorContract
from testkit.contracts.semantic import SemanticStoreContract
from testkit.contracts.skills import SkillStoreContract
from testkit.contracts.source import SourceAdapterContract
from testkit.contracts.usage import UsageSinkContract
from testkit.contracts.users import UserStoreContract
from testkit.contracts.vector import VectorStoreContract

__all__ = [
    "AuditLogContract",
    "CacheStoreContract",
    "CatalogStoreContract",
    "ClockContract",
    "EventNotifierContract",
    "EventStoreContract",
    "FindingStoreContract",
    "ForecastStoreContract",
    "LlmClientContract",
    "OrchestratorContract",
    "QueryCompilerContract",
    "SemanticStoreContract",
    "SessionMemoryContract",
    "SkillStoreContract",
    "SourceAdapterContract",
    "UsageSinkContract",
    "UserStoreContract",
    "VectorStoreContract",
]
