"""T2: the in-process orchestrator passes the Orchestrator contract."""

from typing import Any

import pytest

from harness.core import FakeClock, InMemoryEventStore, Orchestrator
from harness.orchestration import InProcessOrchestrator
from testkit.contracts import OrchestratorContract
from testkit.contracts.orchestrator import CONTRACT_HANDLERS, WHEN, RecordingTools


class TestInProcessOrchestrator(OrchestratorContract):
    @pytest.fixture
    def tools(self) -> RecordingTools:
        return RecordingTools()

    @pytest.fixture
    def orchestrator(self, tools: RecordingTools) -> Orchestrator:
        return InProcessOrchestrator(
            tools,
            InMemoryEventStore(),
            FakeClock(WHEN),
            max_concurrent=4,
            handlers=CONTRACT_HANDLERS,
        )

    @pytest.fixture
    def tool_calls(self, tools: RecordingTools) -> list[tuple[str, str, dict[str, Any]]]:
        return tools.calls
