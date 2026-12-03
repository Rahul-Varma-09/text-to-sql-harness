"""T3: jobs travel through the real Redis broker and result backend from .env.integration:
the API's producer queues by name, a worker consuming the routed queue runs it, and the
result comes back. Needs `make infra-up`."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from celery.contrib.testing.worker import start_worker

from harness.config import load_settings
from harness.core import IngestRun
from harness.jobs import INGEST_QUEUE, CeleryJobs, create_producer, create_worker
from harness.knowledge import RunSummary

pytestmark = pytest.mark.redis

SETTINGS = load_settings(Path(__file__).resolve().parents[3] / ".env.integration", environ={})


async def test_a_queued_ingest_job_runs_on_a_worker_and_reports_back() -> None:
    ran: list[tuple[str, bool]] = []

    async def runner(source_id: str, force: bool) -> RunSummary:
        ran.append((source_id, force))
        return RunSummary(
            run=IngestRun(run_id="run-it", source_id=source_id, started_at=datetime.now(UTC)),
            new=(),
            changed=(),
            unchanged=0,
            removed=(),
            processed=(),
        )

    async def sources() -> Sequence[str]:
        return ["dw_ch"]

    worker_app = create_worker(SETTINGS, runner=runner, sources=sources)
    producer = create_producer(SETTINGS)
    with start_worker(
        worker_app,
        pool="solo",
        queues=[INGEST_QUEUE],
        perform_ping_check=False,
        shutdown_timeout=10,
    ):
        ticket = await CeleryJobs(producer).submit_ingest("dw_ch", force=True)
        assert ticket.state == "queued"
        result = producer.AsyncResult(ticket.job_id).get(timeout=20)
    assert ran == [("dw_ch", True)]
    assert result["run"]["run_id"] == "run-it"
