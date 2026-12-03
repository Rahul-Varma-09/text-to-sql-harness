"""How the API starts background work: on Celery when a broker is configured, otherwise in
the request (development and tests without a broker)."""

from typing import Literal, Protocol
from uuid import uuid4

from celery import Celery

from harness.core import CoreModel
from harness.jobs.celery_app import INGEST_QUEUE, INGEST_SOURCE, IngestRunner
from harness.knowledge import RunSummary


class JobTicket(CoreModel):
    job_id: str
    state: Literal["queued", "succeeded"]
    run: RunSummary | None = None
    """The finished run, when the job ran in the request."""


class JobQueue(Protocol):
    mode: Literal["celery", "inline"]

    async def submit_ingest(self, source_id: str, *, force: bool) -> JobTicket: ...


class CeleryJobs:
    mode: Literal["celery", "inline"] = "celery"

    def __init__(self, producer: Celery) -> None:
        self._producer = producer

    async def submit_ingest(self, source_id: str, *, force: bool) -> JobTicket:
        result = self._producer.send_task(
            INGEST_SOURCE, args=(source_id, force), queue=INGEST_QUEUE
        )
        return JobTicket(job_id=str(result.id), state="queued")


class InlineJobs:
    mode: Literal["celery", "inline"] = "inline"

    def __init__(self, runner: IngestRunner) -> None:
        self._runner = runner

    async def submit_ingest(self, source_id: str, *, force: bool) -> JobTicket:
        run = await self._runner(source_id, force)
        return JobTicket(job_id=f"inline-{uuid4().hex}", state="succeeded", run=run)
