"""In-memory ForecastStore."""

import asyncio
from uuid import UUID

from harness.core.errors import ConflictError
from harness.core.ports.forecasts import ForecastSummary, StoredForecast


def _summary(f: StoredForecast) -> ForecastSummary:
    return ForecastSummary(
        run_id=f.run_id, spec_id=f.spec_id, version=f.version, published_at=f.published_at
    )


class InMemoryForecastStore:
    def __init__(self) -> None:
        self._runs: dict[UUID, StoredForecast] = {}
        self._lock = asyncio.Lock()

    async def save(self, forecast: StoredForecast) -> None:
        async with self._lock:
            if forecast.run_id in self._runs:
                raise ConflictError(f"forecast run {forecast.run_id} is already stored")
            self._runs[forecast.run_id] = forecast

    def _of(self, spec_id: str) -> list[StoredForecast]:
        runs = [r for r in self._runs.values() if r.spec_id == spec_id]
        return sorted(runs, key=lambda r: (r.published_at, str(r.run_id)), reverse=True)

    async def latest(self, spec_id: str) -> StoredForecast | None:
        runs = self._of(spec_id)
        return runs[0] if runs else None

    async def summaries(self) -> list[ForecastSummary]:
        specs = sorted({r.spec_id for r in self._runs.values()})
        return [_summary(self._of(s)[0]) for s in specs]

    async def history(self, spec_id: str, *, limit: int) -> list[ForecastSummary]:
        return [_summary(r) for r in self._of(spec_id)[:limit]]
