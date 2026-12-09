"""AuditLog contract: append-only, newest first, filtered by subject and action."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.core import AuditEntry, AuditLog, ConflictError

T0 = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def entry(entry_id: str, *, minutes: int = 0, **changes: object) -> AuditEntry:
    values: dict[str, object] = {
        "entry_id": entry_id,
        "at": T0 + timedelta(minutes=minutes),
        "actor": "user:u-1",
        "action": "semantic.entity.put",
        "subject": "orders",
        "details": {"before": None, "after": {"name": "orders", "metrics": [{"name": "revenue"}]}},
        "note": "",
    }
    return AuditEntry.model_validate({**values, **changes})


class AuditLogContract:
    @pytest.fixture
    def log(self) -> AuditLog:
        raise NotImplementedError("override the log fixture")

    async def test_records_newest_first(self, log: AuditLog) -> None:
        await log.record(entry("a1", minutes=0))
        await log.record(entry("a3", minutes=2, note="checked with finance"))
        await log.record(entry("a2", minutes=1))
        found = await log.entries()
        assert [e.entry_id for e in found] == ["a3", "a2", "a1"]
        assert found[0] == entry("a3", minutes=2, note="checked with finance")  # round trip

    async def test_filters_and_limit(self, log: AuditLog) -> None:
        await log.record(entry("e1", minutes=0))
        await log.record(
            entry("c1", minutes=1, action="semantic.metric.certify", subject="orders.revenue")
        )
        await log.record(
            entry("c2", minutes=2, action="semantic.metric.decertify", subject="orders.revenue")
        )
        await log.record(
            entry("v1", minutes=3, action="semantic.vocabulary.put", subject="vocabulary")
        )
        metric = await log.entries(subject="orders.revenue")
        assert [e.entry_id for e in metric] == ["c2", "c1"]
        assert [e.entry_id for e in await log.entries(action_prefix="semantic.metric.")] == [
            "c2",
            "c1",
        ]
        assert [e.entry_id for e in await log.entries(limit=2)] == ["v1", "c2"]
        assert await log.entries(subject="nope") == ()

    async def test_equal_times_keep_recording_order(self, log: AuditLog) -> None:
        for entry_id in ("z", "a", "m"):  # ids don't sort the way they were recorded
            await log.record(entry(entry_id))
        assert [e.entry_id for e in await log.entries()] == ["m", "a", "z"]

    async def test_entries_are_never_overwritten(self, log: AuditLog) -> None:
        await log.record(entry("a1"))
        with pytest.raises(ConflictError):
            await log.record(entry("a1", note="rewritten"))
        assert (await log.entries())[0].note == ""

    async def test_latest_per_subject_in_one_read(self, log: AuditLog) -> None:
        metric = "semantic.metric."
        await log.record(entry("r1", minutes=0, action=f"{metric}certify", subject="o.revenue"))
        await log.record(entry("r2", minutes=1, action=f"{metric}decertify", subject="o.revenue"))
        await log.record(entry("r3", minutes=2, subject="o.revenue"))  # another kind of action
        for entry_id in ("c1", "c2"):  # equal times: the later recorded wins
            await log.record(entry(entry_id, action=f"{metric}certify", subject="o.count"))
        await log.record(entry("x1", action=f"{metric}certify", subject="o.other"))
        found = await log.latest(["o.revenue", "o.count", "o.none"], action_prefix=metric)
        assert {s: e.entry_id for s, e in found.items()} == {"o.revenue": "r2", "o.count": "c2"}
        assert (await log.latest(["o.revenue"]))["o.revenue"].entry_id == "r3"
        assert await log.latest([]) == {}
