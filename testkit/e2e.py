"""Browser smoke journeys (P4.7): the real app, built and served, for Playwright to drive.

The API runs from ``.env.integration`` against the test stack's Cube and ClickHouse, with the
model replayed from recordings (``LLM_MODE=replay``; ``make record`` refreshes them). Every
input to a prompt is pinned so recordings stay valid:

- metadata, the search indexes, conversations and caches live in memory, seeded from the
  stack, so the shared development catalog can't change what retrieval finds;
- the search indexes are built before the first question, not in the background;
- the planner's "today" is fixed.

The web app is built into a temporary folder (``vite build``, never ``web/dist``) and served
by the same server, every client-side route falling back to ``index.html``, with the runtime
config at the API's ROUTE_CONFIG as in production.
"""

import asyncio
import contextlib
import dataclasses
import os
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final

import httpx
import uvicorn
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from app.container import Container, build_container
from app.factory import api_prefix, create_app
from harness.config import Settings, load_settings, recording_environ
from harness.core import FakeClock, InMemoryCacheStore, InMemoryStores, InMemoryVectorStore, Role
from harness.memory import SessionMemory
from harness.query import Planner, ResultCache, SemanticCache
from testkit.cube import seed_catalog

REPO: Final = Path(__file__).resolve().parents[1]
TODAY: Final = date(2026, 12, 1)
"""The date questions are asked on: part of every prompt, so fixed."""
READY_TIMEOUT_S: Final = 60.0


@dataclass(frozen=True)
class Account:
    email: str
    password: str
    display_name: str


VIEWER: Final = Account("asha@example.test", "e2e-only-Viewer-7xQ", "Asha Rao")
"""A test user that exists only in this in-memory store, for this run."""


def e2e_settings() -> Settings:
    """``.env.integration`` with metadata in memory; the LLM mode and key from the shell, so
    ``make record`` records these journeys like the other phase tests."""
    base = load_settings(REPO / ".env.integration", environ=recording_environ())
    return base.model_copy(
        update={
            "stores": base.stores.model_copy(update={"meta_db_adapter": "memory"}),
            "auth": base.auth.model_copy(
                update={"bootstrap_admin_email": None, "bootstrap_admin_password": None}
            ),
        }
    )


async def e2e_container(settings: Settings) -> Container:
    stores = InMemoryStores()
    await seed_catalog(settings, catalog=stores.catalog)
    built = build_container(settings, stores=stores, vectors=InMemoryVectorStore())
    # only the planner's clock is fixed: tokens and memory keep real time (Cube refuses a
    # token that expired by the wall clock)
    today = FakeClock(
        datetime.combine(TODAY, datetime.min.time(), tzinfo=UTC) + timedelta(hours=12)
    )
    cache = InMemoryCacheStore(built.clock)
    container = dataclasses.replace(
        built,
        planner=Planner(
            {sid: s.adapter for sid, s in settings.sources.items()},
            today,
            max_rows=settings.query.max_rows,
            timezone=settings.query.timezone,
        ),
        memory=SessionMemory(stores.events, built.clock),
        cache=cache,
        result_cache=ResultCache(cache, built.clock, ttl_s=settings.cache.ttl_s),
        semantic_cache=SemanticCache(
            cache, built.clock, ttl_s=settings.cache.ttl_s, answer_style="e2e"
        ),
    )
    await container.regenerate_cube_model()
    await container.cards.refresh_all()  # before any question, so retrieval is the same
    await container.auth.create_user(
        email=VIEWER.email,
        display_name=VIEWER.display_name,
        password=VIEWER.password,
        roles=frozenset({Role.VIEWER}),
    )
    return container


def build_web(settings: Settings, out_dir: Path) -> Path:
    """The production build of the web app, pointed at this API's runtime config."""
    env = {
        **os.environ,  # noqa: TID251 - npm needs the developer's PATH; nothing here is config
        "VITE_RUNTIME_CONFIG_URL": f"{api_prefix(settings)}{settings.routes.config}",
    }
    command = ["npm", "--prefix", str(REPO / "web"), "run", "build", "--"]
    command += ["--outDir", str(out_dir), "--emptyOutDir"]
    subprocess.run(command, check=True, env=env, capture_output=True, text=True)  # noqa: S603 - fixed npm arguments
    return out_dir


class SinglePageApp(StaticFiles):
    """Static files, with every unknown path answered by ``index.html`` (client routes)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return await super().get_response("index.html", scope)


def _free_port(host: str) -> int:
    with socket.socket() as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


@contextlib.contextmanager
def serve(settings: Settings, web_dir: Path) -> Iterator[str]:
    """Build the app and run it with the built web app on a free local port; yield its base
    URL. Setup and serving share one event loop in a thread of their own, so clients made
    while seeding are the ones that serve requests (and Playwright's loop is left alone)."""
    host = settings.api.host  # API_HOST: local by default
    port = _free_port(host)
    base = f"http://{host}:{port}"
    failed: list[BaseException] = []
    server: list[uvicorn.Server] = []

    async def main() -> None:
        container = await e2e_container(settings)
        app = create_app(container=container)
        app.mount("/", SinglePageApp(directory=web_dir, html=True), name="web")
        server.append(
            uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
        )
        await server[0].serve()

    def run() -> None:
        try:
            asyncio.run(main())
        except BaseException as exc:  # reported to the waiting test below
            failed.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    health = f"{base}{api_prefix(settings)}{settings.routes.health}"
    deadline = time.monotonic() + READY_TIMEOUT_S
    while True:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(health, timeout=2).status_code == 200:
                break
        if failed:
            raise RuntimeError("the e2e app failed to start") from failed[0]
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError(f"the e2e server didn't start on {base}")
        time.sleep(0.2)
    try:
        yield base
    finally:
        if server:
            server[0].should_exit = True
        thread.join(timeout=10)
