"""Selects the query compiler by SEMANTIC_ENGINE from the ``t2s.compilers`` entry points, so
the app never imports an adapter package."""

import logging
from collections.abc import Callable
from importlib.metadata import entry_points

from harness.config import Settings
from harness.core import COMPILERS_ENTRY_POINT_GROUP, Clock, QueryCompiler

log = logging.getLogger(__name__)

CompilerFactory = Callable[[Settings, Clock], QueryCompiler]


class UnknownCompilerError(RuntimeError):
    """SEMANTIC_ENGINE names a compiler that isn't installed."""


def build_compiler(settings: Settings, clock: Clock) -> QueryCompiler | None:
    """None when no compiler is configured yet: ``native`` has none (MongoDB and Cassandra
    compilers come in P5), and Cube needs CUBE_API_URL. Questions then stop before
    compiling, with a clear message."""
    name = settings.semantic.engine
    if name == "cube" and settings.cube.api_url is None:
        log.warning("SEMANTIC_ENGINE=cube but CUBE_API_URL is empty: questions can't be answered")
        return None
    matches = entry_points(group=COMPILERS_ENTRY_POINT_GROUP, name=name)
    if not matches:
        if name == "native":
            return None
        installed = sorted(ep.name for ep in entry_points(group=COMPILERS_ENTRY_POINT_GROUP))
        raise UnknownCompilerError(
            f"SEMANTIC_ENGINE={name} has no compiler installed (available: {installed})"
        )
    factory: CompilerFactory = next(iter(matches)).load()
    return factory(settings, clock)
