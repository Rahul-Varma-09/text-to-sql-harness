"""ASGI entry point: ``app`` is built once from settings (.env, then the values saved on
the Configuration page), with global tracing on."""

from app.configuration import settings_with_saved
from app.container import build_container
from app.factory import create_app
from harness.config import get_settings

_env = get_settings()
app = create_app(
    container=build_container(
        settings_with_saved(_env), base_settings=_env, set_global_tracing=True
    )
)
