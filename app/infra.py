"""The Infra page's probes: one per component this deployment uses, built from the running
container's settings and services (GET admin/infra)."""

import asyncio
import time
from typing import Any

import httpx
import jwt
from celery import Celery
from kombu import Connection
from pydantic import SecretStr

from harness.config import Settings
from harness.core import CacheStore, Clock, StoreBundle, VectorStore
from harness.infra import Check, InfraMonitor, Probe, endpoint
from harness.knowledge import SourceRegistry
from harness.semantic import ALL_DOMAINS_GROUP

PING_KEY = "infra:ping"
"""Read (never written) to round-trip the cache."""
CUBE_LIVE = "livez"
"""Cube's liveness endpoint, at the root of its REST API host. (Its readiness endpoint can't
pass here: our cube.js connects only under a database role named by a signed request.)"""
CUBE_META = "meta"
"""Joined to CUBE_API_PATH: the model, compiled for the request's role and groups."""
PROBE_SUBJECT = "infra-probe"
TOKEN_LIFETIME_S = 60
LLM_MODELS = "models"
"""Joined to an OpenAI-compatible base (ending in /v1): the models the server serves."""


def build_infra_monitor(
    settings: Settings,
    *,
    clock: Clock,
    stores: StoreBundle,
    vectors: VectorStore,
    cache: CacheStore,
    sources: SourceRegistry,
    producer: Celery | None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> InfraMonitor:
    timeout = settings.infra.probe_timeout_s
    probes = [
        _metadata(settings, stores),
        *_sources(settings, sources),
        _vectors(settings, vectors),
        _cache(settings, cache),
        _cube(settings, timeout, transport),
        *_llm(settings, timeout, transport),
        *_jobs(settings, producer, timeout),
    ]
    return InfraMonitor(probes, timeout_s=timeout, clock=clock, secrets=_secrets(settings))


def _metadata(settings: Settings, stores: StoreBundle) -> Probe:
    s = settings.stores
    target = f"{s.meta_db_host}:{s.meta_db_port or 5432}" if s.meta_db_host else None
    return Probe(
        key="metadata",
        name="Metadata store",
        kind="metadata",
        check=stores.ping,
        target=target,
        required=True,
    )


def _sources(settings: Settings, registry: SourceRegistry) -> list[Probe]:
    probes = []
    for source_id, source in sorted(settings.sources.items()):

        async def check(source_id: str = source_id) -> str:
            result = await registry.test_connection(source_id)
            if not result.ok:
                raise ConnectionError(result.detail)
            return result.detail

        target = f"{source.host}:{source.port}" if source.host and source.port else source.host
        probes.append(
            Probe(
                key=f"source:{source_id}",
                name=f"Source {source_id} ({source.adapter})",
                kind="source",
                check=check,
                target=target,
                required=True,
            )
        )
    return probes


def _vectors(settings: Settings, vectors: VectorStore) -> Probe:
    return Probe(
        key="vectors",
        name="Vector store",
        kind="vectors",
        check=vectors.ping,
        target=endpoint(settings.stores.vector_url),
        required=True,
    )


def _cache(settings: Settings, cache: CacheStore) -> Probe:
    url = settings.stores.memory_cache_url

    async def check() -> str:
        await cache.get(PING_KEY)
        return "Redis, shared by every API worker" if url else "in process (not shared)"

    return Probe(
        key="cache",
        name="Cache",
        kind="cache",
        check=check,
        target=endpoint(url.get_secret_value()) if url else None,
    )


def _cube(settings: Settings, timeout: float, transport: httpx.AsyncBaseTransport | None) -> Probe:
    url = settings.cube.api_url
    if url is None:
        reason = "CUBE_API_URL is empty"
        if settings.semantic.engine == "native":
            reason += "; SEMANTIC_ENGINE=native compiles queries without Cube"
        return Probe(key="cube", name="Cube", kind="semantic", check=None, reason=reason)

    base = url.rstrip("/")
    secret = settings.cube.api_secret
    role = settings.auth.default_db_role

    async def check() -> str:
        await _get(f"{base}/{CUBE_LIVE}", timeout, transport)
        if secret is None:
            return "running; CUBE_API_SECRET is empty, so no query was signed"
        now = int(time.time())
        token = jwt.encode(
            {
                "sub": PROBE_SUBJECT,
                "db_role": role,
                "groups": [ALL_DOMAINS_GROUP],
                "iat": now,
                "exp": now + TOKEN_LIFETIME_S,
            },
            secret.get_secret_value(),
            algorithm="HS256",
        )
        meta = f"{base}{settings.cube.api_path}/{CUBE_META}"
        body = await _get(meta, timeout, transport, {"Authorization": token})
        cubes = body.get("cubes")
        count = len(cubes) if isinstance(cubes, list) else 0
        return f"model loaded for role {role}: {count} cube{'s' if count != 1 else ''}"

    return Probe(
        key="cube",
        name="Cube",
        kind="semantic",
        check=check,
        target=endpoint(url),
        required=settings.semantic.engine == "cube",
    )


def _llm(
    settings: Settings, timeout: float, transport: httpx.AsyncBaseTransport | None
) -> list[Probe]:
    llm = settings.llm
    tiers = (
        ("small", "Small model", llm.small_adapter, llm.small_model, llm.small_base_url),
        (
            "frontier",
            "Frontier model",
            llm.frontier_adapter,
            llm.frontier_model,
            llm.frontier_base_url,
        ),
    )
    probes = []
    for tier, label, adapter, model, base_url in tiers:
        key, name = f"llm:{tier}", f"LLM: {label.lower()}"
        if llm.mode in ("replay", "fake"):
            reason = f"LLM_MODE={llm.mode}: answers come from recordings, no server is called"
            if llm.mode == "fake":
                reason = "LLM_MODE=fake: scripted answers, no server is called"
            probes.append(_not_probed(key, name, reason))
        elif adapter == "anthropic":
            reason = f"Anthropic API ({model}): a paid external API, not called from here"
            probes.append(_not_probed(key, name, reason))
        elif base_url:
            probes.append(
                Probe(
                    key=key,
                    name=name,
                    kind="llm",
                    check=_models_check(base_url, model, timeout, transport, llm.local_api_key),
                    target=endpoint(base_url),
                    required=True,
                )
            )
    return probes


def _models_check(
    base_url: str,
    model: str | None,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None,
    key: SecretStr | None,
) -> Check:
    headers = {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {}

    async def check() -> str:
        body = await _get(f"{base_url.rstrip('/')}/{LLM_MODELS}", timeout, transport, headers)
        served = [m.get("id", "") for m in (body.get("data") or []) if isinstance(m, dict)]
        listing = ", ".join(served) or "no models listed"
        if model and served and model not in served:
            return f"serving {listing}; {model} isn't among them"
        return f"serving {listing}"

    return check


def _jobs(settings: Settings, producer: Celery | None, timeout: float) -> list[Probe]:
    broker = settings.celery.broker_url
    if broker is None or producer is None:
        reason = "CELERY_BROKER_URL is empty: jobs run inside the API process"
        return [
            Probe(key="broker", name="Job broker", kind="jobs", check=None, reason=reason),
            Probe(key="workers", name="Workers", kind="jobs", check=None, reason=reason),
        ]
    url = broker.get_secret_value()

    def connect() -> str:
        with Connection(url, connect_timeout=timeout) as connection:
            connection.ensure_connection(max_retries=1)
            return f"{connection.transport_cls} broker reachable"

    def ping() -> str:
        replies = producer.control.ping(timeout=max(timeout - 0.5, 0.5)) or []
        if not replies:
            raise ConnectionError("no worker answered")
        names = sorted(name for reply in replies for name in reply)
        return f"{len(names)} answering: {', '.join(names)}"

    async def broker_check() -> str:
        return await asyncio.to_thread(connect)

    async def workers_check() -> str:
        return await asyncio.to_thread(ping)

    target = endpoint(url)
    return [
        Probe(key="broker", name="Job broker", kind="jobs", check=broker_check, target=target),
        Probe(key="workers", name="Workers", kind="jobs", check=workers_check, target=target),
    ]


def _not_probed(key: str, name: str, reason: str) -> Probe:
    return Probe(
        key=key,
        name=name,
        kind="llm",
        check=None,
        reason=reason,
        required=True,
        state_without_check="not_probed",
    )


async def _get(
    url: str,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=timeout, transport=transport, headers=headers) as http:
        response = await http.get(url)
    response.raise_for_status()
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _secrets(settings: Settings) -> list[str]:
    values = [
        settings.stores.meta_db_password,
        settings.stores.memory_cache_url,
        settings.celery.broker_url,
        settings.cube.api_secret,
        settings.llm.api_key,
        settings.llm.local_api_key,
        *(source.password for source in settings.sources.values()),
    ]
    return [v.get_secret_value() for v in values if v is not None]
