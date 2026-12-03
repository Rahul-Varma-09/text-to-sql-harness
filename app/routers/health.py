"""Liveness. Readiness checks (stores, sources) are added as those services arrive."""

from importlib.metadata import version
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.container import Container
from app.dependencies import get_container

router = APIRouter(tags=["health"])
DISTRIBUTION = "t2s-harness"


class Health(BaseModel):
    status: Literal["ok"]
    app: str
    env: str
    version: str


@router.get("", response_model=Health, summary="Liveness")
async def health(container: Annotated[Container, Depends(get_container)]) -> Health:
    app = container.settings.app
    return Health(status="ok", app=app.name, env=app.env, version=version(DISTRIBUTION))
