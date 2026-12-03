"""Ingestion runs: introspect a source, detect what changed, and run per-object stages only
for objects that are new or whose definition changed.

Incrementality is failure-safe: an object's new hash is stored only after every stage
succeeded for it. If a run fails part-way, the objects it didn't finish still look changed,
so the next run retries exactly those. ``force=True`` re-runs every object (for refreshing
profiles after data drift, since data alone never changes a hash).

Stages are pluggable. ``ObjectStage``s run per new or changed object (profiling, column
grouping, enrichment). ``SourceStage``s run once per run, after the object stages, over all
current objects (relationship inference, enrichment): when something changed, on ``force``,
when the previous run did not succeed (its source stages may never have run), or every run
for stages that gate their own work (``every_run``).
"""

import asyncio
import fnmatch
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Protocol
from uuid import uuid4

from pydantic import JsonValue, NonNegativeInt

from harness.config import SourceSettings
from harness.core import (
    CatalogObject,
    CatalogStore,
    Clock,
    ConflictError,
    CoreModel,
    IngestRun,
    NotFoundError,
    ObjectRef,
    QueryFailedError,
    RunStatus,
    SourceAdapter,
    SourceObject,
)
from harness.knowledge.hashing import object_hash, schema_hash
from harness.knowledge.redact import scrub, secrets_in
from harness.knowledge.registry import SourceAdapterFactory, release
from harness.observability import Tracer

log = logging.getLogger(__name__)


class SourceNotRegisteredError(NotFoundError):
    """Ingestion needs the source registered in the catalog first."""


class RunInProgressError(ConflictError):
    """Another run of the same source has not finished."""


@dataclass
class StageContext:
    """What a stage may use for one run of one source."""

    source_id: str
    run_id: str
    adapter: SourceAdapter
    catalog: CatalogStore
    clock: Clock
    counters: dict[str, int] = field(default_factory=dict)
    objects: tuple[SourceObject, ...] = ()
    """Everything the source reported this run (after exclusions), for stages that need the
    whole schema while working on one object (the naming vocabulary, say)."""

    def count(self, name: str, by: int = 1) -> None:
        """Add to a run statistic (``llm_calls`` is the one the P1 gate watches)."""
        self.counters[name] = self.counters.get(name, 0) + by


class ObjectStage(Protocol):
    """One step of per-object work. Runs only for new or changed objects (or ``force``)."""

    name: str

    async def run(self, context: StageContext, obj: CatalogObject) -> None: ...


class SourceStage(Protocol):
    """Work across a source's objects. ``changed`` holds the objects new, changed or removed
    in this run; ``None`` means treat everything as changed (``force`` or a retry).
    ``every_run`` stages run even when nothing changed (they gate their own work)."""

    name: str
    every_run: bool

    async def run(
        self,
        context: StageContext,
        objects: Sequence[CatalogObject],
        changed: frozenset[ObjectRef] | None,
    ) -> None: ...


class ProfileStage:
    """Samples the object's columns and stores the profiles.

    An object the source cannot read (a view whose declared types drifted from its target,
    say) is counted as ``profile_failed`` and logged, and the run goes on: one broken object
    must not stop a warehouse's ingestion. An unreachable source still fails the run."""

    name = "profile"

    def __init__(self, sample_rows: int) -> None:
        self._sample_rows = sample_rows

    async def run(self, context: StageContext, obj: CatalogObject) -> None:
        ref = obj.object.ref
        try:
            profiles = await context.adapter.profile(ref, self._sample_rows)
        except QueryFailedError as exc:
            log.warning("cannot profile %s.%s: %s", ref.namespace, ref.name, exc)
            context.count("profile_failed")
            return
        await context.catalog.put_profiles(
            obj.object_id, context.run_id, profiles, context.clock.now()
        )
        context.count("profiled")


class RunSummary(CoreModel):
    run: IngestRun
    new: tuple[str, ...]
    changed: tuple[str, ...]
    unchanged: NonNegativeInt
    removed: tuple[str, ...]
    processed: tuple[str, ...]
    """Objects whose stages ran in this run."""


def _label(ref: ObjectRef) -> str:
    return f"{ref.namespace}.{ref.name}"


@dataclass
class _Tally:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: int = 0
    removed: list[str] = field(default_factory=list)
    processed: list[str] = field(default_factory=list)
    touched: set[ObjectRef] = field(default_factory=set)
    hashes: dict[tuple[str, str], str] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)

    def stats(self) -> dict[str, JsonValue]:
        """Run statistics; ``llm_calls`` is always present (the P1 gate checks it is 0 when
        nothing changed)."""
        return {
            "objects": len(self.hashes),
            "new": len(self.new),
            "changed": len(self.changed),
            "unchanged": self.unchanged,
            "removed": len(self.removed),
            "processed": len(self.processed),
            "llm_calls": self.counters.get("llm_calls", 0),
            **{k: v for k, v in self.counters.items() if k != "llm_calls"},
        }


def is_excluded(ref: ObjectRef, patterns: Sequence[str]) -> bool:
    """Whether a table matches one of the exclusion patterns (``INGEST_EXCLUDE_TABLES``):
    shell-style globs, case-insensitive, against its name and ``namespace.name``. Excluded
    tables are never catalogued; one already in the catalog is marked removed on the next run."""
    names = (ref.name.lower(), f"{ref.namespace}.{ref.name}".lower())
    return any(fnmatch.fnmatchcase(name, pattern.lower()) for pattern in patterns for name in names)


class IngestionService:
    def __init__(
        self,
        sources: Mapping[str, SourceSettings],
        catalog: CatalogStore,
        adapters: SourceAdapterFactory,
        clock: Clock,
        *,
        stages: Sequence[ObjectStage],
        source_stages: Sequence[SourceStage] = (),
        stale_after_s: int,
        exclude: Sequence[str] = (),
        tracer: Tracer | None = None,
    ) -> None:
        self._sources = dict(sources)
        self._catalog = catalog
        self._adapters = adapters
        self._clock = clock
        self._stages = tuple(stages)
        self._source_stages = tuple(source_stages)
        self._stale_after = timedelta(seconds=stale_after_s)
        self._tracer = tracer or Tracer("knowledge")
        self._locks: dict[str, asyncio.Lock] = {}
        self._exclude = tuple(exclude)

    async def run(self, source_id: str, *, force: bool = False) -> RunSummary:
        lock = self._locks.setdefault(source_id, asyncio.Lock())
        if lock.locked():
            raise RunInProgressError(f"a run of {source_id!r} is already in progress")
        async with lock:
            return await self._run(source_id, force=force)

    async def _start(self, source_id: str) -> tuple[IngestRun, bool]:
        """The new run, and whether the previous run did not succeed."""
        if source_id not in self._sources:
            raise SourceNotRegisteredError(f"source {source_id!r} is not configured")
        if await self._catalog.get_source(source_id) is None:
            raise SourceNotRegisteredError(f"register source {source_id!r} before ingesting it")
        now = self._clock.now()
        latest = await self._catalog.latest_run(source_id)
        if latest is not None and latest.status is RunStatus.RUNNING:
            if now - latest.started_at < self._stale_after:
                raise RunInProgressError(
                    f"run {latest.run_id} of {source_id!r} started at {latest.started_at:%H:%M} "
                    "and has not finished"
                )
            await self._catalog.update_run(
                latest.model_copy(
                    update={
                        "status": RunStatus.FAILED,
                        "finished_at": now,
                        "error": "abandoned: never finished within the job time limit",
                    }
                )
            )
        run = IngestRun(run_id=f"run-{uuid4().hex}", source_id=source_id, started_at=now)
        await self._catalog.add_run(run)
        return run, latest is not None and latest.status is not RunStatus.SUCCEEDED

    async def _run(self, source_id: str, *, force: bool) -> RunSummary:
        run, retry = await self._start(source_id)
        settings = self._sources[source_id]
        secrets = secrets_in(settings.password)
        tally = _Tally()
        with self._tracer.stage("ingest", source_id=source_id) as span:
            adapter = None
            try:
                adapter = self._adapters(source_id, settings)
                context = StageContext(source_id, run.run_id, adapter, self._catalog, self._clock)
                tally.counters = context.counters
                reported = await adapter.introspect()
                kept = [o for o in reported if not is_excluded(o.ref, self._exclude)]
                if len(kept) < len(reported):  # reported only when it happens
                    context.count("excluded", len(reported) - len(kept))
                context.objects = tuple(kept)
                await self._reconcile(context, run, kept, tally, force)
                await self._source_stages_run(context, tally, everything=force or retry)
            except Exception as exc:
                await self._catalog.update_run(
                    run.model_copy(
                        update={
                            "status": RunStatus.FAILED,
                            "finished_at": self._clock.now(),
                            "error": scrub(f"{type(exc).__name__}: {exc}", secrets),
                            "stats": tally.stats(),
                        }
                    )
                )
                span.set_attribute("t2s.knowledge.run_status", "failed")
                raise
            finally:
                if adapter is not None:
                    await release(adapter)
            finished = run.model_copy(
                update={
                    "status": RunStatus.SUCCEEDED,
                    "finished_at": self._clock.now(),
                    "schema_hash": schema_hash(tally.hashes),
                    "stats": tally.stats(),
                }
            )
            await self._catalog.update_run(finished)
            span.set_attributes(
                {
                    "t2s.knowledge.run_status": "succeeded",
                    "t2s.knowledge.objects_processed": len(tally.processed),
                }
            )
        return RunSummary(
            run=finished,
            new=tuple(tally.new),
            changed=tuple(tally.changed),
            unchanged=tally.unchanged,
            removed=tuple(tally.removed),
            processed=tuple(tally.processed),
        )

    async def _reconcile(
        self,
        context: StageContext,
        run: IngestRun,
        current: Sequence[SourceObject],
        tally: _Tally,
        force: bool,
    ) -> None:
        previous = {
            (o.object.ref.namespace, o.object.ref.name): o
            for o in await self._catalog.list_objects(context.source_id)
        }
        for found in current:
            key = (found.ref.namespace, found.ref.name)
            digest = object_hash(found)
            tally.hashes[key] = digest
            before = previous.pop(key, None)
            label = _label(found.ref)
            if before is None:
                tally.new.append(label)
            elif before.object_hash != digest:
                tally.changed.append(label)
            elif not force:
                tally.unchanged += 1
                # same definition: refresh what introspection says now (e.g. row count)
                await self._catalog.put_object(
                    before.model_copy(update={"object": found, "last_seen_run": run.run_id})
                )
                continue
            await self._process(context, run, found, digest, before)
            tally.processed.append(label)
            tally.touched.add(found.ref)
        gone = [o.object.ref for o in previous.values()]
        await self._catalog.mark_removed(context.source_id, gone, run.run_id)
        tally.removed = [_label(ref) for ref in gone]
        tally.touched.update(gone)

    async def _source_stages_run(
        self, context: StageContext, tally: _Tally, *, everything: bool
    ) -> None:
        due = [s for s in self._source_stages if s.every_run or everything or tally.touched]
        if not due:
            return
        objects = await self._catalog.list_objects(context.source_id)
        changed = None if everything else frozenset(tally.touched)
        for stage in due:
            with self._tracer.stage(stage.name, source_id=context.source_id):
                await stage.run(context, objects, changed)

    async def _process(
        self,
        context: StageContext,
        run: IngestRun,
        found: SourceObject,
        digest: str,
        before: CatalogObject | None,
    ) -> None:
        """Run every stage, then store the new definition and hash. A failing stage leaves
        the stored hash as it was, so the object is retried next run."""
        working = CatalogObject(
            object_id=before.object_id if before else f"o-{uuid4().hex}",
            source_id=context.source_id,
            object=found,
            object_hash=before.object_hash if before else "pending",
            first_seen_run=before.first_seen_run if before else run.run_id,
            last_seen_run=run.run_id,
        )
        if before is None:
            # stages need the object to exist (profiles reference it); "pending" never matches
            working = await self._catalog.put_object(working)
        for stage in self._stages:
            with self._tracer.stage(
                stage.name,
                source_id=context.source_id,
                attributes={"t2s.knowledge.object": _label(found.ref)},
            ):
                await stage.run(context, working)
        await self._catalog.put_object(working.model_copy(update={"object_hash": digest}))
