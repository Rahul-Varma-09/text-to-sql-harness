"""How the API starts background work: on Celery when a broker is configured, otherwise in
the request (development and tests without a broker)."""

import asyncio
from typing import Literal, Protocol
from uuid import UUID, uuid4

from celery import Celery
from pydantic import SecretStr

from harness.core import CoreModel
from harness.jobs.celery_app import (
    AGENTS_QUEUE,
    INGEST_QUEUE,
    INGEST_SOURCE,
    TASK_RUN,
    IngestRunner,
)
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

    @property
    def producer(self) -> Celery:
        """The Celery app tasks are sent with (the Infra page pings the workers through it)."""
        return self._producer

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


class CeleryTaskQueue:
    """The background lane's queue (``harness.orchestration.TaskQueue``, P10.9): a recorded
    task goes to the ``agents`` queue for a worker, with its token (never stored)."""

    def __init__(self, producer: Celery) -> None:
        self._producer = producer

    async def enqueue(self, task_id: UUID, token: SecretStr) -> None:
        await asyncio.to_thread(
            self._producer.send_task,
            TASK_RUN,
            args=(str(task_id), token.get_secret_value()),
            queue=AGENTS_QUEUE,
        )
