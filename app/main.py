"""ASGI entry point: ``app`` is built once from settings, with global tracing on."""

from app.container import build_container
from app.factory import create_app
from harness.config import get_settings

app = create_app(container=build_container(get_settings(), set_global_tracing=True))
