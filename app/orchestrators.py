"""Selects the orchestrator for each lane (ORCH_INTERACTIVE, ORCH_BACKGROUND): ``in_process``
and ``worker`` (tasks run in a Celery worker, P10.9) built in, others from the
``t2s.orchestrators`` entry points (Hermes in dev, P6.8). Each is wrapped in the governed
wrapper; lanes naming the same adapter share one instance."""

from collections.abc import Callable
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Literal

from harness.core import ORCHESTRATORS_ENTRY_POINT_GROUP, Orchestrator
from harness.jobs import CeleryTaskQueue, create_producer
from harness.orchestration import (
    WORKER,
    GovernedOrchestrator,
    InProcessOrchestrator,
    QueuedOrchestrator,
)

if TYPE_CHECKING:
    from app.container import Container

Lane = Literal["interactive", "background"]
IN_PROCESS = "in_process"


class UnknownOrchestratorError(RuntimeError):
    """ORCH_* names an orchestrator that isn't installed, or one this deployment can't run."""


def build_orchestrators(container: Container) -> dict[Lane, GovernedOrchestrator]:
    settings = container.settings
    names: dict[Lane, str] = {
        "interactive": settings.orchestration.interactive,
        "background": settings.orchestration.background,
    }
    built: dict[str, GovernedOrchestrator] = {}
    for name in dict.fromkeys(names.values()):
        built[name] = GovernedOrchestrator(
            _adapter(name, container),
            container.tool_tokens,
            container.stores.audit,
            container.clock,
            default_tool_units=settings.orchestration.tool_units,
            max_depth=settings.governance.delegation_max_depth,
        )
    return {lane: built[name] for lane, name in names.items()}


def _adapter(name: str, container: Container) -> Orchestrator:
    if name == IN_PROCESS:
        return InProcessOrchestrator(
            container.gateway,
            container.stores.events,
            container.clock,
            max_concurrent=container.settings.orchestration.max_concurrent,
            handlers=container.task_handlers,
        )
    if name == WORKER:
        return _worker(container)
    matches = entry_points(group=ORCHESTRATORS_ENTRY_POINT_GROUP, name=name)
    if not matches:
        raise UnknownOrchestratorError(f"no orchestrator named {name!r} is installed")
    factory: Callable[[Container], Orchestrator] = next(iter(matches)).load()
    return factory(container)


def _worker(container: Container) -> Orchestrator:
    """Tasks go to Celery's ``agents`` queue; the worker verifies their tokens and writes their
    events, so the API and the workers must share the broker, the cache (Redis) and the
    event store."""
    settings = container.settings
    if settings.celery.broker_url is None:
        raise UnknownOrchestratorError(
            f"ORCH_*={WORKER} needs CELERY_BROKER_URL: the tasks run on a Celery worker"
        )
    if settings.stores.memory_cache_url is None:
        raise UnknownOrchestratorError(
            f"ORCH_*={WORKER} needs MEMORY_CACHE_URL: the worker checks task tokens in the "
            "cache the API issued them in"
        )
    orch = settings.orchestration
    return QueuedOrchestrator(
        CeleryTaskQueue(create_producer(settings)),
        container.stores.events,
        container.clock,
        kinds=container.task_handlers.keys(),
        poll_s=orch.worker_poll_ms / 1000,
    )
