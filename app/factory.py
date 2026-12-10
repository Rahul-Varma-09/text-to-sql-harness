"""FastAPI app factory. Every path comes from settings: routers mount at
``API_BASE_PATH/API_VERSION + ROUTE_<KEY>``; nothing here names a path literally."""

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from importlib.metadata import version

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.body_limit import BodyLimitMiddleware
from app.container import Container, build_container
from app.errors import install_error_handlers
from app.routers import (
    admin,
    approvals,
    ask,
    auth,
    config,
    evals,
    forecasts,
    health,
    insights,
    mcp,
    review,
    semantic,
    sessions,
    sources,
)
from harness.config import Settings, get_settings
from harness.knowledge import release
from harness.observability import install_log_masking

log = logging.getLogger(__name__)

DISTRIBUTION = "t2s-harness"

ROUTERS: Mapping[str, APIRouter] = {
    "health": health.router,
    "config": config.router,
    "auth": auth.router,
    "sources": sources.router,
    "review": review.router,
    "semantic": semantic.router,
    "ask": ask.router,
    "sessions": sessions.router,
    "approvals": approvals.router,
    "insights": insights.router,
    "forecasts": forecasts.router,
    "admin": admin.router,
    "evals": evals.router,
    "mcp": mcp.router,
}
"""Route key (a RouteSettings field) -> router. Feature routers register here as they land."""


def api_prefix(settings: Settings) -> str:
    return f"{settings.api.base_path}/{settings.api.version}"


def create_app(settings: Settings | None = None, *, container: Container | None = None) -> FastAPI:
    if container is None:
        container = build_container(settings or get_settings())
    settings = container.settings
    prefix = api_prefix(settings)
    routes = settings.routes
    docs = settings.api.docs_enabled

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await container.stores.open()
        try:
            if settings.stores.meta_db_startup_writes:  # else the deployment SQL creates it
                await container.auth.ensure_bootstrap_admin()
            await container.sync_skills()  # SKILLS_DIR's versions in the registry (P9.1)
            await container.refresh_skills()  # the pipeline uses the active versions (P9.2)
            # loading the gateway checks the tool policy: a bad one stops start-up
            log.info("tool policy %s", container.gateway.policy_version)
            # the semantic store may have changed while the app was down (it is files)
            await container.regenerate_cube_model()
            warming = asyncio.create_task(container.warm_compiler())  # C6, in the background
            indexing = asyncio.create_task(container.refresh_indexes())  # likewise
            await container.task_board.start()  # built from the events, then live
            # tasks a stopped process left unfinished end as failed once past their deadline
            unfinished = [t.task_id for t in container.task_board.tasks() if not t.done]
            await container.overdue_tasks.start(unfinished)
            yield
        finally:
            warming.cancel()
            indexing.cancel()
            await container.overdue_tasks.stop()
            await container.task_board.stop()
            await container.close_stores()
            await release(container.compiler)
            await container.source_pool.close()
            await release(container.cache)
            await release(container.vectors)
            container.telemetry.shutdown()

    app = FastAPI(
        title=settings.app.name,
        version=version(DISTRIBUTION),
        docs_url=f"{prefix}{routes.docs}" if docs else None,
        openapi_url=f"{prefix}{routes.openapi}" if docs else None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,  # no OAuth flows; avoids an unprefixed route
        lifespan=lifespan,
        # FastAPI's native tracing: one span per request with the full route template,
        # on our provider. Exporters come only from our settings, never FastAPI's env setup.
        telemetry={
            "tracer_provider": container.telemetry.provider,
            "tracing": True,
            "operation_spans": False,
            "metrics": False,
            "logs": False,
            "auto_configure": False,
        },
    )
    app.state.container = container
    install_log_masking()  # no personal data in any log line (P10.6, S2)
    install_error_handlers(app)

    mcp.published_names(container.capabilities)  # two tools publishing as one name: refuse
    for key, router in ROUTERS.items():
        app.include_router(router, prefix=prefix + getattr(routes, key))

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.api.cors_origins),
        allow_credentials=False,  # bearer tokens travel in headers, not cookies
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )
    # outermost: an oversized body is refused before CORS or any route reads it (P10.6, S1)
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.api.max_body_bytes)
    return app
