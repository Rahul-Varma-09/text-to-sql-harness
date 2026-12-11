"""Connectivity checks for the Infra page: every component the app depends on, probed at
once, each bounded by a timeout, none able to fail the others."""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, NonNegativeInt

from harness.core import Clock, CoreModel

ComponentKind = Literal["metadata", "source", "vectors", "cache", "semantic", "llm", "jobs"]
ComponentState = Literal["up", "down", "not_configured", "not_probed"]
"""``not_configured``: the app runs without it (its settings are empty). ``not_probed``: in
use but deliberately not called from here (a paid API, or LLM answers from recordings)."""

Check = Callable[[], Awaitable[str]]
"""One round trip; returns what answered (a server version, a count). Raises if down."""


class ComponentStatus(CoreModel):
    key: str
    """Stable id, e.g. ``metadata``, ``source:dw_ch``, ``llm:small``."""
    name: str
    kind: ComponentKind
    state: ComponentState
    target: str | None
    """Where it is: ``host:port`` only, never credentials or paths."""
    detail: str
    """What answered, or why it is down; scrubbed of secrets."""
    latency_ms: NonNegativeInt | None
    required: bool
    """Whether the app needs it to answer questions (else a feature degrades)."""


class InfraReport(CoreModel):
    checked_at: AwareDatetime
    timeout_s: float
    components: tuple[ComponentStatus, ...]


@dataclass(frozen=True)
class Probe:
    key: str
    name: str
    kind: ComponentKind
    check: Check | None
    """None: not configured or not probed (``reason`` says which and why)."""
    target: str | None = None
    required: bool = False
    reason: str = ""
    state_without_check: Literal["not_configured", "not_probed"] = "not_configured"


_USERINFO = re.compile(r"(?<=//)[^/@\s]+@")


def endpoint(url: str | None) -> str | None:
    """``host:port`` of ``url`` (or the host alone), dropping user, password and path."""
    if not url:
        return None
    parts = urlsplit(url if "//" in url else f"//{url}")
    if not parts.hostname:
        return None
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{parts.hostname}:{port}" if port else parts.hostname


def scrub(text: str, secrets: Sequence[str]) -> str:
    """Remove every secret and any URL user-info (``//user:pass@``) from ``text``."""
    text = _USERINFO.sub("***@", text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


class InfraMonitor:
    def __init__(
        self,
        probes: Sequence[Probe],
        *,
        timeout_s: float,
        clock: Clock,
        secrets: Sequence[str] = (),
    ) -> None:
        keys = [p.key for p in probes]
        if len(keys) != len(set(keys)):
            raise ValueError(f"duplicate probe keys: {sorted(keys)}")
        self._probes = tuple(probes)
        self._timeout = timeout_s
        self._clock = clock
        self._secrets = tuple(s for s in secrets if s)

    async def check(self) -> InfraReport:
        started = self._clock.now()
        statuses = await asyncio.gather(*(self._run(probe) for probe in self._probes))
        return InfraReport(checked_at=started, timeout_s=self._timeout, components=tuple(statuses))

    async def _run(self, probe: Probe) -> ComponentStatus:
        def status(state: ComponentState, detail: str, latency: int | None) -> ComponentStatus:
            return ComponentStatus(
                key=probe.key,
                name=probe.name,
                kind=probe.kind,
                state=state,
                target=probe.target,
                detail=scrub(detail, self._secrets),
                latency_ms=latency,
                required=probe.required,
            )

        if probe.check is None:
            return status(probe.state_without_check, probe.reason, None)
        started = time.monotonic()
        try:
            detail = await asyncio.wait_for(probe.check(), self._timeout)
        except TimeoutError:
            return status("down", f"no answer within {self._timeout:g}s", None)
        except Exception as exc:
            message = str(exc).strip().splitlines()[0][:300] if str(exc).strip() else ""
            reason = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
            return status("down", reason, int((time.monotonic() - started) * 1000))
        return status("up", detail, int((time.monotonic() - started) * 1000))
