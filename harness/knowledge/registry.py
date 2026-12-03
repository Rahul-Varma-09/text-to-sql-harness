"""Source registry: which sources exist, whether they are registered in the catalog, and
whether they can be reached.

Connection details come only from settings (``SOURCE_IDS`` and ``SOURCE__<ID>__HOST``, ``PORT``,
``USER``, ``PASSWORD``, ``DATABASE``, ``SECURE``; the password injected from the secret manager in
production). Registering a source records its catalog metadata; it never stores or accepts
connection details. Nothing this service returns contains the password: views show host,
port, user and databases, and connection-test details are scrubbed.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from typing import Annotated

from pydantic import AwareDatetime, Field, NonNegativeInt

from harness.config import SourceSettings
from harness.core import (
    CatalogSource,
    CatalogStore,
    Clock,
    CoreModel,
    Identifier,
    IngestRun,
    NotFoundError,
    SourceAdapter,
)
from harness.knowledge.redact import scrub, secrets_in
from harness.observability import Tracer

SourceAdapterFactory = Callable[[str, SourceSettings], SourceAdapter]
"""Builds the adapter for (source_id, its settings); the app resolves it by adapter name."""


class SourceNotConfiguredError(NotFoundError):
    """The source id is not in SOURCE_IDS (or has no SOURCE__<ID>__* block)."""


class SourceView(CoreModel):
    source_id: Identifier
    configured: bool
    """In SOURCE_IDS now. A registered source removed from settings stays visible."""
    adapter: str | None
    host: str | None
    port: int | None
    """None = the adapter's default port."""
    user: str | None
    database: tuple[str, ...]
    secure: bool | None
    """None when the source is no longer configured. The password is never part of a view."""
    db_role: str | None
    analytics_route: str | None
    registered: bool
    display_name: str | None
    description: str
    registered_at: AwareDatetime | None
    updated_at: AwareDatetime | None
    last_run: IngestRun | None


class ConnectionTest(CoreModel):
    source_id: Identifier
    ok: bool
    detail: str
    """Scrubbed of the DSN and password."""
    latency_ms: NonNegativeInt
    checked_at: AwareDatetime


DisplayName = Annotated[str, Field(min_length=1, max_length=120)]
Description = Annotated[str, Field(max_length=2000)]


class _Registration(CoreModel):
    display_name: DisplayName
    description: Description


async def release(adapter: object) -> None:
    """Close an adapter's connections when it has any (ClickHouse keeps an HTTP session); the
    port has no ``close``, so adapters without one need nothing."""
    close = getattr(adapter, "close", None)
    if callable(close):
        await close()


class SourceRegistry:
    def __init__(
        self,
        sources: Mapping[str, SourceSettings],
        catalog: CatalogStore,
        adapters: SourceAdapterFactory,
        clock: Clock,
        *,
        connect_timeout_s: float,
        tracer: Tracer | None = None,
    ) -> None:
        self._sources = dict(sources)
        self._catalog = catalog
        self._adapters = adapters
        self._clock = clock
        self._timeout = connect_timeout_s
        self._tracer = tracer or Tracer("knowledge")

    def _settings(self, source_id: str) -> SourceSettings:
        settings = self._sources.get(source_id)
        if settings is None:
            raise SourceNotConfiguredError(
                f"source {source_id!r} is not configured: add it to SOURCE_IDS and set "
                f"SOURCE__{source_id.upper()}__ADAPTER (and its HOST, PORT, USER, PASSWORD, "
                "DATABASE) in the environment"
            )
        return settings

    async def _view(self, source_id: str) -> SourceView:
        settings = self._sources.get(source_id)
        registered = await self._catalog.get_source(source_id)
        return SourceView(
            source_id=source_id,
            configured=settings is not None,
            adapter=settings.adapter if settings else (registered.engine if registered else None),
            host=settings.host if settings else None,
            port=settings.port if settings else None,
            user=settings.user if settings else None,
            database=settings.database if settings else (),
            secure=settings.secure if settings else None,
            db_role=settings.role if settings else None,
            analytics_route=settings.analytics_route if settings else None,
            registered=registered is not None,
            display_name=registered.display_name if registered else None,
            description=registered.description if registered else "",
            registered_at=registered.created_at if registered else None,
            updated_at=registered.updated_at if registered else None,
            last_run=await self._catalog.latest_run(source_id) if registered else None,
        )

    async def list(self) -> list[SourceView]:
        """Configured sources, plus registered ones that are no longer configured."""
        ids = set(self._sources) | {s.source_id for s in await self._catalog.list_sources()}
        return [await self._view(source_id) for source_id in sorted(ids)]

    async def get(self, source_id: str) -> SourceView:
        if source_id not in self._sources and await self._catalog.get_source(source_id) is None:
            raise SourceNotConfiguredError(f"no source {source_id!r}")
        return await self._view(source_id)

    async def register(
        self, source_id: str, display_name: str, description: str = ""
    ) -> SourceView:
        """Create or update the catalog entry of a configured source (idempotent)."""
        settings = self._settings(source_id)
        fields = _Registration(display_name=display_name, description=description)
        now = self._clock.now()
        existing = await self._catalog.get_source(source_id)
        await self._catalog.upsert_source(
            CatalogSource(
                source_id=source_id,
                engine=settings.adapter,
                display_name=fields.display_name,
                description=fields.description,
                created_at=existing.created_at if existing else now,
                updated_at=now,
            )
        )
        return await self._view(source_id)

    async def test_connection(self, source_id: str) -> ConnectionTest:
        """Reach the source with its adapter. Never raises for an unreachable source: the
        result says why, scrubbed of secrets."""
        settings = self._settings(source_id)
        secrets = secrets_in(settings.password)
        started = time.monotonic()
        with self._tracer.stage("test_connection", source_id=source_id) as span:
            adapter = None
            try:
                adapter = self._adapters(source_id, settings)
                check = await asyncio.wait_for(adapter.test_connection(), self._timeout)
                ok, detail = check.ok, check.detail
            except TimeoutError:
                ok, detail = False, f"no answer within {self._timeout:g}s"
            except Exception as exc:
                ok, detail = False, f"{type(exc).__name__}: {exc}"
            finally:
                if adapter is not None:
                    await release(adapter)
            span.set_attribute("t2s.knowledge.connection_ok", ok)
        return ConnectionTest(
            source_id=source_id,
            ok=ok,
            detail=scrub(detail, secrets),
            latency_ms=int((time.monotonic() - started) * 1000),
            checked_at=self._clock.now(),
        )
