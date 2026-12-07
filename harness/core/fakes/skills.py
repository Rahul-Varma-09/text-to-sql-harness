"""In-memory SkillStore."""

import asyncio
from collections.abc import Sequence

from harness.core.errors import ConcurrencyConflictError, ConflictError
from harness.core.ports.skills import SkillStatus, SkillVersion


class InMemorySkillStore:
    def __init__(self) -> None:
        self._versions: dict[tuple[str, str], SkillVersion] = {}
        self._lock = asyncio.Lock()

    async def add(self, version: SkillVersion) -> None:
        async with self._lock:
            key = (version.name, version.version)
            if key in self._versions:
                raise ConflictError(f"{version.ref} is already registered")
            self._check_one_active({**self._versions, key: version})
            self._versions[key] = version

    async def get(self, name: str, version: str) -> SkillVersion | None:
        return self._versions.get((name, version))

    async def versions(self, name: str) -> list[SkillVersion]:
        found = [v for (n, _), v in self._versions.items() if n == name]
        return sorted(found, key=lambda v: (v.registered_at, v.version))

    async def names(self) -> list[str]:
        return sorted({n for n, _ in self._versions})

    async def apply(self, changes: Sequence[tuple[SkillVersion, SkillStatus]]) -> None:
        async with self._lock:
            updated = dict(self._versions)
            for record, expected in changes:
                key = (record.name, record.version)
                current = self._versions.get(key)
                if current is None or current.status is not expected:
                    found = current.status.value if current else "missing"
                    raise ConcurrencyConflictError(
                        f"{record.ref} is {found}, not {expected.value}: it changed meanwhile"
                    )
                updated[key] = record
            self._check_one_active(updated)
            self._versions = updated

    @staticmethod
    def _check_one_active(versions: dict[tuple[str, str], SkillVersion]) -> None:
        active = [n for (n, _), v in versions.items() if v.status is SkillStatus.ACTIVE]
        if dupes := sorted({n for n in active if active.count(n) > 1}):
            raise ConflictError(f"more than one active version of {', '.join(dupes)}")
