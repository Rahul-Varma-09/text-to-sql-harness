"""Semantic and result caches (P3.10), in the cache store (Redis with MEMORY_CACHE_URL).

**Result cache** — the rows of one validated statement, keyed by a hash of the source, its
dialect, the **database role** and the exact statement. The role is part of the key because
row policies give two roles different rows for the same SQL (P3.7). Reused across questions:
two different plans that compile to the same SQL share it.

**Semantic cache** — a whole answer (rows, summary, chart and the written answer), keyed by a
hash of the resolved plan (dates already resolved, so "last month" asked on 2 and on 15 Dec
is one entry; ``today`` itself is left out), the semantic model's version, the role and
domains the user reads as, and how answers are written (the composer's skill and number
style). A hit skips compiling, validating, running and composing: the question costs the
router and IR generation only. Template fallback answers (P3.8) are not stored, so a later
ask can do better.

**Freshness.** Every entry expires after ``CACHE_TTL_S``. A request can ask for fresher data
with ``max_age_s`` (0: don't use the cache); an older entry counts as a miss. A hit reports
when its data was fetched, so the answer can say "as of". A change to the semantic model
(a new certification, an edited metric) changes its version, so answers built on the old
model are never served; ``SemanticCache.invalidate`` also clears them at once. A source's
results can be dropped with ``ResultCache.invalidate_source``.

An entry that can't be read back (written by an older version of the harness) counts as a
miss and is removed."""

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Final

from pydantic import JsonValue, ValidationError

from harness.core import (
    CacheStore,
    Clock,
    CompiledQuery,
    CoreModel,
    Principal,
    QueryPlan,
    QueryResult,
    SemanticModel,
)
from harness.observability import Tracer
from harness.query.compose import Answer
from harness.query.execute import Execution

log = logging.getLogger(__name__)

RESULT_PREFIX: Final = "result:"
SEMANTIC_PREFIX: Final = "semantic:"


def _digest(payload: dict[str, JsonValue]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def semantic_version(model: SemanticModel) -> str:
    """A hash of the semantic model: any change to an entity, a member, a join, a
    certification or the vocabulary changes it."""
    return hashlib.sha256(model.model_dump_json().encode()).hexdigest()[:16]


def _scope(principal: Principal) -> dict[str, JsonValue]:
    """What decides which rows and members a user sees: their database role and domains."""
    domains: list[JsonValue] = [*sorted(principal.domains)]
    return {"db_role": principal.db_role, "domains": domains}


class _Entry(CoreModel):
    fetched_at: datetime
    """When the rows were read from the source."""


class CachedResult(_Entry):
    result: QueryResult


class ResultHit(CoreModel):
    result: QueryResult
    fetched_at: datetime
    age_s: float


class CachedAnswer(_Entry):
    execution: Execution
    answer: Answer
    statement: str
    """The SQL that produced the rows, for the trace."""


class SemanticHit(CoreModel):
    execution: Execution
    answer: Answer
    statement: str
    fetched_at: datetime
    age_s: float


class _Cache:
    def __init__(
        self, store: CacheStore, clock: Clock, *, ttl_s: int, tracer: Tracer | None
    ) -> None:
        self._store = store
        self._clock = clock
        self._ttl_s = ttl_s
        self._tracer = tracer or Tracer("query")

    def _age(self, fetched_at: datetime) -> float:
        return max(0.0, (self._clock.now() - fetched_at).total_seconds())

    async def _read[T: _Entry](
        self, key: str, kind: type[T], max_age_s: float | None, stage: str
    ) -> tuple[T | None, float | None]:
        """The entry under ``key`` when fresh enough; a stale or unreadable one is a miss."""
        with self._tracer.stage(stage) as span:
            if max_age_s is not None and max_age_s <= 0:
                span.set_attribute("t2s.cache.hit", False)
                span.set_attribute("t2s.cache.miss", "fresh data asked for")
                return None, None
            raw = await self._store.get(key)
            entry: T | None = None
            if raw is not None:
                try:
                    entry = kind.model_validate_json(raw)
                except (ValidationError, ValueError) as exc:
                    log.warning("dropping an unreadable cache entry %s: %s", key, exc)
                    await self._store.delete([key])
            if entry is None:
                span.set_attribute("t2s.cache.hit", False)
                span.set_attribute("t2s.cache.miss", "not cached")
                return None, None
            age = self._age(entry.fetched_at)
            limit = self._ttl_s if max_age_s is None else min(max_age_s, self._ttl_s)
            if age > limit:
                span.set_attribute("t2s.cache.hit", False)
                span.set_attribute("t2s.cache.miss", "older than asked for")
                return None, age
            span.set_attribute("t2s.cache.hit", True)
            span.set_attribute("t2s.cache.age_s", age)
            return entry, age

    async def _write(self, key: str, entry: CoreModel) -> None:
        await self._store.set(key, entry.model_dump_json().encode(), self._ttl_s)


class ResultCache(_Cache):
    def __init__(
        self, store: CacheStore, clock: Clock, *, ttl_s: int, tracer: Tracer | None = None
    ) -> None:
        super().__init__(store, clock, ttl_s=ttl_s, tracer=tracer)

    @staticmethod
    def key(plan: QueryPlan, compiled: CompiledQuery, principal: Principal) -> str:
        return ResultCache.statement_key(plan.source_id, compiled, principal, plan.limit)

    @staticmethod
    def statement_key(
        source_id: str, compiled: CompiledQuery, principal: Principal, limit: int
    ) -> str:
        """The key of a statement's result on a source, as one role, at one row limit. L2's
        model-written SQL (P5.1) has no plan and is cached by this alone."""
        digest = _digest(
            {
                "engine": compiled.engine,
                "statement": compiled.statement,
                "parameters": dict(compiled.parameters),
                "db_role": principal.db_role,
                "limit": limit,
            }
        )
        return f"{RESULT_PREFIX}{source_id}:{digest}"

    async def get(
        self,
        plan: QueryPlan,
        compiled: CompiledQuery,
        principal: Principal,
        *,
        max_age_s: float | None = None,
    ) -> ResultHit | None:
        return await self.get_key(self.key(plan, compiled, principal), max_age_s=max_age_s)

    async def get_key(self, key: str, *, max_age_s: float | None = None) -> ResultHit | None:
        entry, age = await self._read(key, CachedResult, max_age_s, "result_cache")
        if entry is None or age is None:
            return None
        return ResultHit(result=entry.result, fetched_at=entry.fetched_at, age_s=age)

    async def put(
        self, plan: QueryPlan, compiled: CompiledQuery, principal: Principal, result: QueryResult
    ) -> None:
        await self.put_key(self.key(plan, compiled, principal), result)

    async def put_key(self, key: str, result: QueryResult) -> None:
        await self._write(key, CachedResult(result=result, fetched_at=self._clock.now()))

    async def invalidate_source(self, source_id: str) -> int:
        """Drop every result from one source (e.g. after a reload)."""
        return await self._store.delete_prefix(f"{RESULT_PREFIX}{source_id}:")


class SemanticCache(_Cache):
    def __init__(
        self,
        store: CacheStore,
        clock: Clock,
        *,
        ttl_s: int,
        answer_style: str | Callable[[], str],
        tracer: Tracer | None = None,
    ) -> None:
        """``answer_style`` identifies how answers are written (the composer's skill hash and
        number style): a change to it must not serve answers written the old way."""
        super().__init__(store, clock, ttl_s=ttl_s, tracer=tracer)
        self._style = answer_style

    def key(self, plan: QueryPlan, model_version: str, principal: Principal) -> str:
        resolved: dict[str, JsonValue] = plan.model_dump(mode="json", exclude={"today"})
        digest = _digest(
            {
                "plan": resolved,
                "model": model_version,
                "scope": _scope(principal),
                "style": self._style() if callable(self._style) else self._style,
            }
        )
        return f"{SEMANTIC_PREFIX}{digest}"

    async def get(
        self,
        plan: QueryPlan,
        model_version: str,
        principal: Principal,
        *,
        max_age_s: float | None = None,
    ) -> SemanticHit | None:
        entry, age = await self._read(
            self.key(plan, model_version, principal), CachedAnswer, max_age_s, "semantic_cache"
        )
        if entry is None or age is None:
            return None
        return SemanticHit(
            execution=entry.execution,
            answer=entry.answer,
            statement=entry.statement,
            fetched_at=entry.fetched_at,
            age_s=age,
        )

    async def put(
        self,
        plan: QueryPlan,
        model_version: str,
        principal: Principal,
        *,
        execution: Execution,
        answer: Answer,
        statement: str,
        fetched_at: datetime | None = None,
    ) -> bool:
        """Store the answer; a template fallback is not stored. Returns whether it was.
        ``fetched_at`` is when the rows were read (a result-cache hit is older than now)."""
        if answer.fallback:
            return False
        await self._write(
            self.key(plan, model_version, principal),
            CachedAnswer(
                execution=execution,
                answer=answer,
                statement=statement,
                fetched_at=fetched_at or self._clock.now(),
            ),
        )
        return True

    async def invalidate(self) -> int:
        """Drop every cached answer (after a change to the semantic model)."""
        return await self._store.delete_prefix(SEMANTIC_PREFIX)
