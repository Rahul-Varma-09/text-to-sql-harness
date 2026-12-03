"""Public runtime configuration for the web app (no authentication, no secrets)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.container import Container
from app.dependencies import get_container
from app.runtime_config import build_runtime_config

router = APIRouter(tags=["config"])


@router.get("", summary="Runtime configuration for the web app")
async def runtime_config(container: Annotated[Container, Depends(get_container)]) -> dict[str, Any]:
    return build_runtime_config(container.settings)
