"""AuditLog port: an append-only record of who changed what, when and why. Semantic changes
and certifications write to it (P2.7); governance and Laya threshold edits will too."""

from collections.abc import Collection, Mapping, Sequence
from typing import Protocol, runtime_checkable

from pydantic import AwareDatetime, Field, JsonValue, PositiveInt

from harness.core._base import CoreModel, NonEmptyStr


class AuditEntry(CoreModel):
    entry_id: NonEmptyStr
    at: AwareDatetime
    actor: NonEmptyStr
    """Who: ``user:<id>`` for people, ``job:<name>`` for scheduled work."""
    action: NonEmptyStr
    """What, dotted: ``semantic.entity.put``, ``semantic.metric.certify``..."""
    subject: NonEmptyStr
    """What it was done to: ``orders`` (an entity), ``orders.revenue`` (a metric)."""
    details: dict[str, JsonValue] = Field(default_factory=dict)
    """The change itself, e.g. the definition before and after."""
    note: str = ""


@runtime_checkable
class AuditLog(Protocol):
    async def record(self, entry: AuditEntry) -> None:
        """Append. Entries are never changed or removed; an existing ``entry_id`` is refused
        with ``ConflictError``."""
        ...

    async def entries(
        self,
        *,
        subject: str | None = None,
        action_prefix: str | None = None,
        limit: PositiveInt = 100,
    ) -> Sequence[AuditEntry]:
        """Newest first (equal times: the later recorded first), optionally for one subject
        and/or actions starting with ``action_prefix``."""
        ...

    async def latest(
        self, subjects: Collection[str], *, action_prefix: str | None = None
    ) -> Mapping[str, AuditEntry]:
        """The newest entry for each of ``subjects`` (optionally among actions starting with
        ``action_prefix``), in one read; a subject with none is left out."""
        ...
