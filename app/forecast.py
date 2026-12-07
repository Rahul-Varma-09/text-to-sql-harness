"""Forecast queries (P8): a QueryIR run the way chat runs one, as the forecast runner's own
service principal under FORECAST_DB_ROLE, with no model involved."""

from typing import TYPE_CHECKING

from pydantic import JsonValue

from app.insights import QueriesAs
from harness.core import Principal, PrincipalKind, QueryIR, Role
from harness.forecast import ForecastService

if TYPE_CHECKING:
    from app.container import Container

FORECAST_ID = "forecast-runner"


def forecast_principal(db_role: str) -> Principal:
    return Principal(
        subject_id=FORECAST_ID,
        kind=PrincipalKind.SERVICE,
        display_name="Forecast runner",
        roles=frozenset({Role.ANALYST}),
        db_role=db_role,
    )


class ForecastQueries(QueriesAs):
    """The forecast runner's queries, as its service principal."""

    def __init__(self, container: Container) -> None:
        super().__init__(container, forecast_principal(container.settings.forecast.db_role))


class ChatForecasts:
    """The query plane's ``ForecastLookup``: a chat answer's published forecast, as JSON."""

    def __init__(self, service: ForecastService) -> None:
        self._service = service

    async def for_query(self, ir: QueryIR) -> dict[str, JsonValue] | None:
        block = await self._service.for_query(ir)
        return block.model_dump(mode="json") if block is not None else None
