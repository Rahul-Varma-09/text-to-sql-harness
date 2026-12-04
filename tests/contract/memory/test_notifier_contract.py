"""T2: the in-memory event store passes the EventNotifier contract."""

import pytest

from harness.core import EventNotifier, EventStore, InMemoryEventStore
from testkit.contracts import EventNotifierContract


class TestInMemoryEventNotifier(EventNotifierContract):
    @pytest.fixture
    def memory(self) -> InMemoryEventStore:
        return InMemoryEventStore()

    @pytest.fixture
    def notifier(self, memory: InMemoryEventStore) -> EventNotifier:
        return memory

    @pytest.fixture
    def store(self, memory: InMemoryEventStore) -> EventStore:
        return memory
