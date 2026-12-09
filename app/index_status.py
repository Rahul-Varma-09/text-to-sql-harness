"""Where the refresh of what derives from the semantic model stands: the cards, the value
index and the Cube model, rebuilt after a change or on request (``Container.semantic_changed``).
``GET /semantic/index/rebuild`` returns it, so the UI can draw a progress bar.

It is kept in this process only: with several API workers, each reports its own runs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from harness.knowledge import Progress
from harness.semantic import IndexRebuild

State = Literal["idle", "queued", "running", "done", "failed"]


class IndexStatus(BaseModel):
    state: State = "idle"
    stage: str = ""
    """What is happening now, for a person: "Embedding 178 cards"."""
    done: int = 0
    total: int = 0
    """Units of work (documents to embed, plus one for the Cube model), known up front."""
    percent: int = 0
    values: bool = False
    """Whether the run rebuilds the value index too (a certification's run doesn't)."""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result: IndexRebuild | None = None
    error: str = ""


class IndexProgress:
    def __init__(self) -> None:
        self._status = IndexStatus()
        self._progress: Progress | None = None

    def queue(self) -> None:
        """A run was asked for and will start shortly (unless one is already under way)."""
        if self._status.state != "running":
            self._status = IndexStatus(state="queued", values=True)  # a full rebuild
            self._progress = None

    def start(self, *, values: bool, at: datetime) -> Progress:
        self._progress = Progress()
        self._status = IndexStatus(state="running", values=values, started_at=at)
        return self._progress

    def finish(
        self, *, at: datetime, result: IndexRebuild | None, error: str = "", more: bool = False
    ) -> None:
        """``more``: another run follows at once, so report queued rather than done."""
        progress = self._progress or Progress()
        self._status = IndexStatus(
            state="queued" if more else "failed" if error else "done",
            stage="" if error else "Done",
            done=progress.done,
            total=progress.total,
            percent=100 if not error else round(progress.fraction * 100),
            values=self._status.values,
            started_at=self._status.started_at,
            finished_at=at,
            result=result,
            error=error,
        )
        self._progress = None

    def status(self) -> IndexStatus:
        progress = self._progress
        if progress is None or self._status.state != "running":
            return self._status
        return self._status.model_copy(
            update={
                "stage": progress.stage,
                "done": progress.done,
                "total": progress.total,
                "percent": min(round(progress.fraction * 100), 99),  # 100 only once finished
            }
        )
