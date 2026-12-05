"""Port Protocols are runtime-checkable and structurally typed."""

from datetime import UTC, datetime
from typing import Protocol

import pytest

from harness.core import (
    PORTS,
    AuditLog,
    CacheStore,
    CatalogStore,
    Clock,
    DigestSender,
    EventStore,
    FindingStore,
    LlmClient,
    QueryCompiler,
    SemanticStore,
    SourceAdapter,
    TicketSink,
    UsageSink,
    UserStore,
    VectorStore,
)


@pytest.mark.parametrize("port", PORTS, ids=lambda p: p.__name__)
def test_ports_are_runtime_checkable_protocols(port: type) -> None:
    assert issubclass(port, Protocol)
    assert getattr(port, "_is_runtime_protocol", False)


def test_ports_list_is_complete() -> None:
    assert set(PORTS) == {
        AuditLog,
        CacheStore,
        CatalogStore,
        Clock,
        DigestSender,
        EventStore,
        FindingStore,
        LlmClient,
        QueryCompiler,
        SemanticStore,
        SourceAdapter,
        TicketSink,
        UsageSink,
        UserStore,
        VectorStore,
    }


class _FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)


def test_structural_implementation_satisfies_a_port() -> None:
    clock: Clock = _FixedClock()  # mypy checks the structure statically
    assert isinstance(clock, Clock)
    assert not isinstance(object(), Clock)
