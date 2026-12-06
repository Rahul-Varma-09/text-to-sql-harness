"""Forecast queries (P8): a QueryIR run the way chat runs one, as the forecast runner's own
service principal under FORECAST_DB_ROLE, with no model involved."""

from typing import TYPE_CHECKING

from app.insights import QueriesAs
from harness.core import Principal, PrincipalKind, Role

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
