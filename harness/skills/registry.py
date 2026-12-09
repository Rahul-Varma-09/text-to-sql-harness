"""The skills registry (P9.1): every version of every skill, its content hash, its lifecycle
and its eval scores; promote and roll back.

**A version is immutable.** ``name@version`` is registered once, with the sha256 of its whole
SKILL.md. The same version with other content is refused (**hash mismatch**): changing what a
model is told means a new version. Content read back from the store is hashed again before
use, so an edited row is refused too.

**Lifecycle** (``SkillStatus``)::

    candidate --promote--> active --promote another--> retired --promote--> active
        |                    |
     withdraw             rollback --> rolled_back (the version active before it is active again)
        v
    withdrawn

At most one version of a skill is active; promoting one retires the one before, in one
change. **Promoting** needs eval scores, and a candidate may not score worse than the active
version on ``SKILLS_PROMOTE_METRIC`` (beyond ``SKILLS_PROMOTE_TOLERANCE``) unless it is forced,
with a note. **Rolling back** takes the active version out and makes the version that was
active before it active again. Every change is audited (``skills.version.*``) with who, when
and why.

**Sync** registers what ``SKILLS_DIR`` holds: each folder's SKILL.md version is added as a
candidate; the version ``SKILLS_PINNED`` names becomes active only for a skill with no active
version yet (a fresh registry). A SKILL.md whose text changed without a new version is reported
and not registered.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Final
from uuid import uuid4

from pydantic import Field, JsonValue

from harness.core import (
    AuditEntry,
    AuditLog,
    Clock,
    CoreModel,
    NotFoundError,
    SkillStatus,
    SkillStore,
    SkillVersion,
)
from harness.skills.loader import SKILL_FILE, SkillError, content_hash, parse_skill

SYNC_ACTOR: Final = "system:skills-sync"
REGISTER = "skills.version.register"
EVALUATE = "skills.version.evaluate"
PROMOTE = "skills.version.promote"
ROLLBACK = "skills.version.rollback"
WITHDRAW = "skills.version.withdraw"


class SkillHashMismatchError(SkillError):
    """A version's content isn't what was registered under it."""


class LifecycleError(SkillError):
    """The change doesn't fit the version's status, or the promotion gate refuses it."""


class Mismatch(CoreModel):
    ref: str
    registered_hash: str
    file_hash: str


class SyncReport(CoreModel):
    registered: list[str] = Field(default_factory=list)
    activated: list[str] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)
    mismatched: list[Mismatch] = Field(default_factory=list)
    invalid: dict[str, str] = Field(default_factory=dict)
    """Folder -> why its SKILL.md couldn't be read."""
    unpinned_missing: list[str] = Field(default_factory=list)
    """Pins naming a version that isn't on disk or registered."""
    unregistered: list[str] = Field(default_factory=list)
    """Versions on disk the registry doesn't hold (``check`` only: it registers nothing)."""


class SkillSummary(CoreModel):
    name: str
    active: SkillVersion | None
    versions: list[SkillVersion]


def verify(version: SkillVersion) -> SkillVersion:
    """``version`` itself, once its content hashes to what was registered."""
    actual = content_hash(version.content.encode("utf-8"))
    if actual != version.content_hash:
        raise SkillHashMismatchError(
            f"{version.ref}: its content hashes to {actual[:12]}…, not the "
            f"{version.content_hash[:12]}… it was registered with"
        )
    return version


class SkillRegistry:
    def __init__(
        self,
        store: SkillStore,
        audit: AuditLog,
        clock: Clock,
        *,
        promote_metric: str,
        promote_tolerance: float,
    ) -> None:
        self._store = store
        self._audit = audit
        self._clock = clock
        self.promote_metric = promote_metric
        self.promote_tolerance = promote_tolerance

    # -------------------------------------------------------------- reading

    async def get(self, name: str, version: str) -> SkillVersion:
        found = await self._store.get(name, version)
        if found is None:
            raise NotFoundError(f"no skill {name}@{version} is registered")
        return found

    async def active(self, name: str) -> SkillVersion:
        """The active version of ``name``, its content checked against its hash."""
        active = [v for v in await self._store.versions(name) if v.status is SkillStatus.ACTIVE]
        if not active:
            raise NotFoundError(f"skill {name} has no active version")
        return verify(active[0])

    async def versions(self, name: str) -> list[SkillVersion]:
        return await self._store.versions(name)

    async def catalog(self) -> list[SkillSummary]:
        summaries = []
        for name in await self._store.names():
            versions = await self._store.versions(name)
            active = next((v for v in versions if v.status is SkillStatus.ACTIVE), None)
            summaries.append(SkillSummary(name=name, active=active, versions=versions))
        return summaries

    # -------------------------------------------------------------- registering

    async def register(
        self, raw: bytes, *, by: str, status: SkillStatus = SkillStatus.CANDIDATE, where: str = ""
    ) -> SkillVersion:
        """Add a SKILL.md as a new version (a candidate, or ``status``). The same version with
        the same content returns what is registered; with other content, a hash mismatch."""
        skill = parse_skill(raw, where or "SKILL.md")
        existing = await self._store.get(skill.name, skill.version)
        if existing is not None:
            if existing.content_hash != skill.content_hash:
                raise SkillHashMismatchError(
                    f"{skill.name}@{skill.version} is registered with other content "
                    f"({existing.content_hash[:12]}…, this is {skill.content_hash[:12]}…); "
                    "a changed skill needs a new metadata.version"
                )
            return existing
        now = self._clock.now()
        version = SkillVersion(
            name=skill.name,
            version=skill.version,
            content_hash=skill.content_hash,
            description=skill.description,
            content=raw.decode("utf-8"),
            status=status,
            registered_at=now,
            registered_by=by,
            activated_at=now if status is SkillStatus.ACTIVE else None,
        )
        await self._store.add(version)
        await self._record(by, REGISTER, version, {"status": status.value})
        return version

    async def sync(self, skills_dir: Path, pins: Mapping[str, str]) -> SyncReport:
        """Register every SKILL.md under ``skills_dir``; activate the pinned version of a skill
        that has none active yet."""
        report = SyncReport()
        on_disk: set[str] = set()
        for path in sorted(skills_dir.glob(f"*/{SKILL_FILE}")):
            folder = path.parent.name
            raw = path.read_bytes()
            try:
                skill = parse_skill(raw, str(path), name=folder)
            except SkillError as exc:
                report.invalid[folder] = str(exc)
                continue
            ref = f"{skill.name}@{skill.version}"
            on_disk.add(ref)
            versions = await self._store.versions(skill.name)
            has_active = any(v.status is SkillStatus.ACTIVE for v in versions)
            pinned = pins.get(skill.name) == skill.version
            try:
                existing = await self._store.get(skill.name, skill.version)
                version = await self.register(
                    raw,
                    by=SYNC_ACTOR,
                    status=SkillStatus.ACTIVE
                    if pinned and not has_active
                    else SkillStatus.CANDIDATE,
                    where=str(path),
                )
            except SkillHashMismatchError:
                stored = await self._store.get(skill.name, skill.version)
                report.mismatched.append(
                    Mismatch(
                        ref=ref,
                        registered_hash=stored.content_hash if stored else "",
                        file_hash=skill.content_hash,
                    )
                )
                continue
            if existing is None:
                report.registered.append(ref)
                if version.status is SkillStatus.ACTIVE:
                    report.activated.append(ref)
            else:
                report.unchanged.append(ref)
                if pinned and not has_active and version.status is SkillStatus.CANDIDATE:
                    await self.promote(
                        skill.name, skill.version, by=SYNC_ACTOR, note="SKILLS_PINNED", force=True
                    )
                    report.activated.append(ref)
        for name, pinned_version in pins.items():
            ref = f"{name}@{pinned_version}"
            if ref not in on_disk and await self._store.get(name, pinned_version) is None:
                report.unpinned_missing.append(ref)
        return report

    async def check(self, skills_dir: Path, pins: Mapping[str, str]) -> SyncReport:
        """What ``sync`` would find, without writing: versions on disk not registered, ones
        registered with other content, and pins naming a version nobody registered. For
        deployments whose database is set up by its own scripts
        (META_DB_STARTUP_WRITES=false)."""
        report = SyncReport()
        for path in sorted(skills_dir.glob(f"*/{SKILL_FILE}")):
            folder = path.parent.name
            try:
                skill = parse_skill(path.read_bytes(), str(path), name=folder)
            except SkillError as exc:
                report.invalid[folder] = str(exc)
                continue
            ref = f"{skill.name}@{skill.version}"
            stored = await self._store.get(skill.name, skill.version)
            if stored is None:
                report.unregistered.append(ref)
            elif stored.content_hash != skill.content_hash:
                report.mismatched.append(
                    Mismatch(
                        ref=ref, registered_hash=stored.content_hash, file_hash=skill.content_hash
                    )
                )
            else:
                report.unchanged.append(ref)
        for name, pinned_version in pins.items():
            if await self._store.get(name, pinned_version) is None:
                report.unpinned_missing.append(f"{name}@{pinned_version}")
        return report

    # -------------------------------------------------------------- lifecycle

    async def record_eval(
        self, name: str, version: str, scores: Mapping[str, float], *, run: str, by: str
    ) -> SkillVersion:
        """Keep the scores of an eval run for a version (replacing earlier ones)."""
        current = await self.get(name, version)
        if current.status in {SkillStatus.WITHDRAWN, SkillStatus.ROLLED_BACK}:
            raise LifecycleError(f"{current.ref} is {current.status.value}; it isn't evaluated")
        updated = current.model_copy(
            update={"eval_scores": dict(scores), "evaluated_at": self._clock.now(), "eval_run": run}
        )
        await self._store.apply([(updated, current.status)])
        await self._record(by, EVALUATE, updated, {"scores": dict(scores), "run": run})
        return updated

    async def promote(
        self, name: str, version: str, *, by: str, note: str = "", force: bool = False
    ) -> SkillVersion:
        """Make ``version`` the active one; the version active before is retired."""
        target = verify(await self.get(name, version))
        if target.status not in {SkillStatus.CANDIDATE, SkillStatus.RETIRED}:
            raise LifecycleError(
                f"{target.ref} is {target.status.value}; only a candidate or a retired version "
                "is promoted"
            )
        if force and not note.strip():
            raise LifecycleError("a forced promotion needs a note saying why")
        current = next(
            (v for v in await self._store.versions(name) if v.status is SkillStatus.ACTIVE), None
        )
        if not force:
            self._gate(target, current)
        now = self._clock.now()
        changes: list[tuple[SkillVersion, SkillStatus]] = [
            (
                target.model_copy(
                    update={"status": SkillStatus.ACTIVE, "activated_at": now, "retired_at": None}
                ),
                target.status,
            )
        ]
        if current is not None:
            changes.append(
                (
                    current.model_copy(update={"status": SkillStatus.RETIRED, "retired_at": now}),
                    SkillStatus.ACTIVE,
                )
            )
        await self._store.apply(changes)
        await self._record(
            by,
            PROMOTE,
            changes[0][0],
            {"replaced": current.version if current else None, "forced": force},
            note,
        )
        return changes[0][0]

    def _gate(self, target: SkillVersion, current: SkillVersion | None) -> None:
        if not target.eval_scores:
            raise LifecycleError(f"{target.ref} has no eval scores; evaluate it before promoting")
        if current is None:
            return
        metric = self.promote_metric
        new, old = target.eval_scores.get(metric), current.eval_scores.get(metric)
        if new is None:
            raise LifecycleError(f"{target.ref} has no {metric} score to compare")
        if old is not None and new < old - self.promote_tolerance:
            raise LifecycleError(
                f"{target.ref} scores {new:g} on {metric}, below the active {current.ref}'s "
                f"{old:g}; force it with a note to promote anyway"
            )

    async def rollback(self, name: str, *, by: str, note: str = "") -> SkillVersion:
        """Take the active version out; the version active before it is active again."""
        versions = await self._store.versions(name)
        current = next((v for v in versions if v.status is SkillStatus.ACTIVE), None)
        if current is None:
            raise LifecycleError(f"skill {name} has no active version to roll back")
        earlier = [
            v
            for v in versions
            if v.status is SkillStatus.RETIRED
            and v.activated_at is not None
            and current.activated_at is not None
            and v.activated_at < current.activated_at
        ]
        if not earlier:
            raise LifecycleError(f"{current.ref} has no earlier active version to go back to")
        previous = verify(max(earlier, key=lambda v: v.activated_at or v.registered_at))
        now = self._clock.now()
        restored = previous.model_copy(
            update={"status": SkillStatus.ACTIVE, "activated_at": now, "retired_at": None}
        )
        await self._store.apply(
            [
                (
                    current.model_copy(
                        update={"status": SkillStatus.ROLLED_BACK, "retired_at": now}
                    ),
                    SkillStatus.ACTIVE,
                ),
                (restored, SkillStatus.RETIRED),
            ]
        )
        await self._record(by, ROLLBACK, restored, {"rolled_back": current.version}, note)
        return restored

    async def withdraw(self, name: str, version: str, *, by: str, note: str = "") -> SkillVersion:
        """A candidate that will never be promoted."""
        target = await self.get(name, version)
        if target.status is not SkillStatus.CANDIDATE:
            raise LifecycleError(
                f"{target.ref} is {target.status.value}; only a candidate is withdrawn"
            )
        withdrawn = target.model_copy(
            update={"status": SkillStatus.WITHDRAWN, "retired_at": self._clock.now()}
        )
        await self._store.apply([(withdrawn, SkillStatus.CANDIDATE)])
        await self._record(by, WITHDRAW, withdrawn, {}, note)
        return withdrawn

    async def _record(
        self,
        actor: str,
        action: str,
        version: SkillVersion,
        details: dict[str, JsonValue],
        note: str = "",
    ) -> None:
        await self._audit.record(
            AuditEntry(
                entry_id=f"audit-{uuid4().hex}",
                at=self._clock.now(),
                actor=actor,
                action=action,
                subject=f"skill:{version.ref}",
                details={"content_hash": version.content_hash, **details},
                note=note.strip(),
            )
        )
