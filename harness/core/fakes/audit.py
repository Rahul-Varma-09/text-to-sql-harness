"""In-memory AuditLog."""

from collections.abc import Collection, Mapping, Sequence

from harness.core.errors import ConflictError
from harness.core.ports.audit import AuditEntry


class InMemoryAuditLog:
    def __init__(self) -> None:
        self._entries: dict[str, tuple[int, AuditEntry]] = {}

    async def record(self, entry: AuditEntry) -> None:
        if entry.entry_id in self._entries:
            raise ConflictError(f"audit entry {entry.entry_id!r} already exists")
        self._entries[entry.entry_id] = (len(self._entries), entry)

    async def entries(
        self,
        *,
        subject: str | None = None,
        action_prefix: str | None = None,
        limit: int = 100,
    ) -> Sequence[AuditEntry]:
        found = [
            (seq, e)
            for seq, e in self._entries.values()
            if (subject is None or e.subject == subject)
            and (action_prefix is None or e.action.startswith(action_prefix))
        ]
        found.sort(key=lambda item: (item[1].at, item[0]), reverse=True)
        return tuple(e for _, e in found[:limit])

    async def latest(
        self, subjects: Collection[str], *, action_prefix: str | None = None
    ) -> Mapping[str, AuditEntry]:
        wanted = set(subjects)
        found: dict[str, AuditEntry] = {}
        for e in await self.entries(action_prefix=action_prefix, limit=len(self._entries) or 1):
            if e.subject in wanted:
                found.setdefault(e.subject, e)  # newest first: the first seen is the latest
        return found
