"""Selects the orchestrator for each lane (ORCH_INTERACTIVE, ORCH_BACKGROUND): ``in_process``
built in, others from the ``t2s.orchestrators`` entry points (Hermes in dev, P6.8). Each is
wrapped in the governed wrapper; lanes naming the same adapter share one instance."""

from collections.abc import Callable
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Literal

from harness.core import ORCHESTRATORS_ENTRY_POINT_GROUP, Orchestrator
from harness.orchestration import GovernedOrchestrator, InProcessOrchestrator

if TYPE_CHECKING:
    from app.container import Container

Lane = Literal["interactive", "background"]
IN_PROCESS = "in_process"


class UnknownOrchestratorError(RuntimeError):
    """ORCH_* names an orchestrator that isn't installed."""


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
    matches = entry_points(group=ORCHESTRATORS_ENTRY_POINT_GROUP, name=name)
    if not matches:
        raise UnknownOrchestratorError(f"no orchestrator named {name!r} is installed")
    factory: Callable[[Container], Orchestrator] = next(iter(matches)).load()
    return factory(container)
