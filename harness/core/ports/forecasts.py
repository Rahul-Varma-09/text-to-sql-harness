"""ForecastStore port (P8.8): every published forecast run, kept so the explorer, chat and
scenarios read the latest without building it again. A run is stored whole, as the forecast
module's document (what was built, selected and published); the store only knows its spec,
version and publication time."""

from typing import Protocol, runtime_checkable
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue

from harness.core._base import CoreModel, NonEmptyStr


class ForecastSummary(CoreModel):
    run_id: UUID
    spec_id: NonEmptyStr
    version: NonEmptyStr
    published_at: AwareDatetime


class StoredForecast(ForecastSummary):
    document: dict[str, JsonValue] = Field(default_factory=dict)


@runtime_checkable
class ForecastStore(Protocol):
    async def save(self, forecast: StoredForecast) -> None:
        """Keep a run. Runs are never changed or removed; a run id stored twice is refused
        (``ConflictError``)."""
        ...

    async def latest(self, spec_id: str) -> StoredForecast | None:
        """The most recently published run of ``spec_id`` (None: never published)."""
        ...

    async def summaries(self) -> list[ForecastSummary]:
        """The latest run of every spec, without documents, by spec id."""
        ...

    async def history(self, spec_id: str, *, limit: int) -> list[ForecastSummary]:
        """Up to ``limit`` runs of ``spec_id``, newest first, without documents."""
        ...
