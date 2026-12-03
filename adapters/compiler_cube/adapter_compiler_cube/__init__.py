"""QueryCompiler on Cube Core. Selected by ``SEMANTIC_ENGINE=cube`` through the
``t2s.compilers`` entry point."""

from adapter_compiler_cube.compiler import CubeCompiler, groups
from adapter_compiler_cube.query import cube_value, inline_params, to_cube_query
from harness.config import Settings
from harness.core import Clock


def cube_compiler(settings: Settings, clock: Clock) -> CubeCompiler:
    """Entry point for ``SEMANTIC_ENGINE=cube``."""
    cube = settings.cube
    if cube.api_url is None or cube.api_secret is None:
        raise ValueError("SEMANTIC_ENGINE=cube needs CUBE_API_URL and CUBE_API_SECRET")
    return CubeCompiler(
        cube.api_url,
        cube.api_secret.get_secret_value(),
        api_path=cube.api_path,
        timeout_s=cube.timeout_s,
        clock=clock,
    )


__all__ = [
    "CubeCompiler",
    "cube_compiler",
    "cube_value",
    "groups",
    "inline_params",
    "to_cube_query",
]
