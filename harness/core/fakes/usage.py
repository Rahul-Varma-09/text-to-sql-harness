"""In-memory UsageSink."""

from harness.core.ports.usage import UsageRecord


class InMemoryUsageSink:
    def __init__(self) -> None:
        self.records: list[UsageRecord] = []

    def record(self, usage: UsageRecord) -> None:
        self.records.append(usage)
