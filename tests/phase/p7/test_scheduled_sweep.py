"""P7.10 end to end: the insights sweep as Beat would start it (the Celery task, run eagerly
by the worker app) against the test stack's Cube and ClickHouse seed. Needs ``make infra-up``.

Every finding the rules, monitors and growth detectors make is re-validated through the real
query path and judged by Laya; a second sweep finds the same things again without adding
any, and checks them again."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.container import Container, build_container
from app.jobs import build_worker
from harness.config import Settings, load_settings
from harness.core import FindingQuery, InMemoryStores
from harness.jobs import BEAT_INSIGHTS_SWEEP, INSIGHTS_QUEUE, INSIGHTS_SWEEP

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
ALL = FindingQuery(limit=200)


def _settings() -> Settings:
    base = load_settings(REPO_ROOT / ".env.integration", environ={})
    # findings in memory: the stack's metadata database stays as it was
    return base.model_copy(
        update={"stores": base.stores.model_copy(update={"meta_db_adapter": "memory"})}
    )


def _containers(settings: Settings, stores: InMemoryStores) -> Callable[[], Container]:
    """A fresh container per task, as the worker builds them, over one set of stores."""
    return lambda: build_container(settings, stores=stores)


def test_the_scheduled_sweep_detects_validates_and_judges() -> None:
    # the task runs its own event loop, as on a worker
    settings = _settings()
    stores = InMemoryStores()
    app = build_worker(settings, containers=_containers(settings, stores), eager=True)
    entry = app.conf.beat_schedule[BEAT_INSIGHTS_SWEEP]
    assert (entry["task"], entry["options"]["queue"]) == (INSIGHTS_SWEEP, INSIGHTS_QUEUE)

    first = app.tasks[INSIGHTS_SWEEP].apply().get()
    assert first["failures"] == []
    assert {d["name"]: d["status"] for d in first["detectors"]} == {
        "invariant_rules": "ok",
        "anomaly": "ok",
        "growth": "ok",
    }
    found = first["findings"]
    assert found >= 1  # the seed breaks the starter rules
    assert first["validated"] == {"verified": found}  # every number reproduces
    assert sum(first["verdicts"].values()) == found

    inbox = asyncio.run(stores.findings.page(ALL, now=datetime.now(UTC), half_life_h=24))
    assert inbox.total == found
    for f in inbox.items:
        assert f.validation is not None
        assert f.validation.status == "verified"
        assert f.verdict is not None

    second = app.tasks[INSIGHTS_SWEEP].apply().get()
    assert second["findings"] == found  # the same things, not new ones
    assert second["validated"] == {"verified": found}  # found again: checked again
    again = asyncio.run(stores.findings.page(ALL, now=datetime.now(UTC), half_life_h=24))
    assert {f.times_seen for f in again.items} == {2}
    sweeps = asyncio.run(stores.audit.entries(action_prefix="insights.sweep.completed"))
    assert [e.subject for e in sweeps] == [second["sweep_id"], first["sweep_id"]]
