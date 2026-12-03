"""Record and replay LLM calls. A recording is keyed by a hash of the request, the adapter
and the model ID, so changing any of them misses and forces a deliberate ``make record``."""

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from harness.core import LlmClient, LlmRequest, LlmResponse, LlmTier, ReplayMissError

_UNSAFE = re.compile(r"[^a-z0-9_-]+")


class Cassette(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    format: Literal[1] = 1
    key: str
    adapter: str
    model: str
    request: LlmRequest
    response: LlmResponse


class CassetteKeys:
    """Computes the replay key for a request from the adapter and model of its tier."""

    def __init__(self, adapters: Mapping[LlmTier, str], models: Mapping[LlmTier, str | None]):
        self._adapters = dict(adapters)
        self._models = dict(models)

    def identity(self, request: LlmRequest) -> tuple[str, str]:
        return self._adapters[request.tier], self._models.get(request.tier) or ""

    def key(self, request: LlmRequest) -> str:
        adapter, model = self.identity(request)
        payload = {"adapter": adapter, "model": model, "request": request.model_dump(mode="json")}
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class CassetteStore:
    """One JSON file per recording: ``<dir>/<purpose>/<key>.json``."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, purpose: str, key: str) -> Path:
        folder = _UNSAFE.sub("_", purpose.lower()).strip("_") or "unnamed"
        return self.directory / folder / f"{key}.json"

    def load(self, purpose: str, key: str) -> Cassette | None:
        path = self.path(purpose, key)
        if not path.is_file():
            return None
        return Cassette.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, cassette: Cassette) -> Path:
        path = self.path(cassette.request.purpose, cassette.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(cassette.model_dump(mode="json"), indent=2, sort_keys=True)
        path.write_text(body + "\n", encoding="utf-8")
        return path


class RecordingLlmClient:
    """Calls ``inner`` (a live client) and saves every exchange for later replay."""

    def __init__(self, inner: LlmClient, store: CassetteStore, keys: CassetteKeys) -> None:
        self._inner, self._store, self._keys = inner, store, keys

    async def complete(self, request: LlmRequest) -> LlmResponse:
        response = await self._inner.complete(request)
        adapter, model = self._keys.identity(request)
        self._store.save(
            Cassette(
                key=self._keys.key(request),
                adapter=adapter,
                model=model,
                request=request,
                response=response,
            )
        )
        return response


class ReplayLlmClient:
    """Answers only from recordings; never touches the network."""

    def __init__(self, store: CassetteStore, keys: CassetteKeys) -> None:
        self._store, self._keys = store, keys

    async def complete(self, request: LlmRequest) -> LlmResponse:
        key = self._keys.key(request)
        cassette = self._store.load(request.purpose, key)
        if cassette is None:
            raise ReplayMissError(
                f"no recording for purpose {request.purpose!r} (key {key[:12]}…) under "
                f"{self._store.directory}; run `make record` to refresh recordings"
            )
        return cassette.response
