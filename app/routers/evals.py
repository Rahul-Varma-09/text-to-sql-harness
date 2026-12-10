"""Eval runs (P10.8): the golden-set and agent runs in ``EVAL_REPORT_DIR``, each compared with
the run before it of the same set and mode, for the Evals page. Analysts and admins."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.container import Container
from app.dependencies import get_container, require_roles
from harness.core import Principal, Role
from harness.evals import RunDetail, RunListing

router = APIRouter(tags=["evals"])
Deps = Annotated[Container, Depends(get_container)]
Reader = Annotated[Principal, Depends(require_roles(Role.ANALYST, Role.ADMIN))]


@router.get("/runs", response_model=list[RunListing])
async def runs(_: Reader, container: Deps) -> list[RunListing]:
    """Every run, newest first, with how many cases regressed or were fixed since the last."""
    return container.eval_history.runs()


@router.get("/runs/{run_id}", response_model=RunDetail)
async def run(run_id: str, _: Reader, container: Deps) -> RunDetail:
    """One run: its summary, every case, and the cases that changed since the run before."""
    return container.eval_history.run(run_id)
