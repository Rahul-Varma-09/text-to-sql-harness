"""T2: session memory on the in-memory event store (the same suite runs on Postgres in T3)."""

import pytest

from harness.core import EventStore, InMemoryEventStore
from testkit.contracts import SessionMemoryContract


class TestSessionMemoryInMemory(SessionMemoryContract):
    @pytest.fixture
    def events(self) -> EventStore:
        return InMemoryEventStore()
