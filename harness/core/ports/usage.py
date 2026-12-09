"""UsageSink port: where per-call LLM usage goes. P0.6 adds cost and the OTLP-backed sink."""

import contextlib
from contextvars import ContextVar, Token
from typing import Literal, Protocol, runtime_checkable

from pydantic import AwareDatetime, NonNegativeInt

from harness.core._base import CoreModel, NonEmptyStr
from harness.core.ports.llm import LlmTier

UsageSource = Literal["live", "replay", "fake"]


class UsageRecord(CoreModel):
    purpose: NonEmptyStr
    tier: LlmTier
    model: NonEmptyStr
    source: UsageSource
    """Where the answer came from; replayed and fake calls cost nothing."""
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    cache_read_tokens: NonNegativeInt
    cache_write_tokens: NonNegativeInt
    latency_ms: NonNegativeInt
    stop_reason: NonEmptyStr
    recorded_at: AwareDatetime


@runtime_checkable
class UsageSink(Protocol):
    def record(self, usage: UsageRecord) -> None:
        """Accept one record. Must be cheap and must not raise on valid input."""
        ...


class UsageScope(CoreModel):
    """Who and what an LLM call is spent for (P10.5): the user it serves (the one an agent
    acts for) and the lane (``L1``, ``L2``, ``agent.analyst``...). Unset for background work
    no person asked for."""

    user: str | None = None
    lane: str | None = None


_SCOPE: ContextVar[UsageScope] = ContextVar("t2s_usage_scope", default=UsageScope())  # noqa: B039


def usage_scope() -> UsageScope:
    """The scope of the work running now (``UsageScope()`` outside any)."""
    return _SCOPE.get()


def set_usage_scope(*, user: str | None = None, lane: str | None = None) -> Token[UsageScope]:
    """Attribute the LLM calls from here on, in this task, to ``user`` and ``lane`` (each kept
    as it is when not given). The ask pipeline sets it per question, the orchestrator per
    task; a new asyncio task starts with a copy of its creator's. Returns the token that
    ``reset_usage_scope`` takes to put back what was there before."""
    current = _SCOPE.get()
    return _SCOPE.set(UsageScope(user=user or current.user, lane=lane or current.lane))


def reset_usage_scope(token: Token[UsageScope]) -> None:
    """Put back the scope from before ``token``'s ``set_usage_scope`` (and any set after it);
    a token from another context (a generator closed elsewhere) is ignored."""
    with contextlib.suppress(ValueError):
        _SCOPE.reset(token)
