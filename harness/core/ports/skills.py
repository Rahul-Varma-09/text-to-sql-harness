"""SkillStore port (P9.1): every registered version of every skill, kept whole (its SKILL.md
text and content hash), with its lifecycle status and eval scores. At most one version of a
skill is active."""

from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import AwareDatetime, ConfigDict, Field

from harness.core._base import CoreModel, NonEmptyStr


class SkillStatus(StrEnum):
    CANDIDATE = "candidate"
    """Registered, not in use; may be evaluated and promoted."""
    ACTIVE = "active"
    """The version the app loads. At most one per skill."""
    RETIRED = "retired"
    """Was active, replaced by a promotion; may be promoted again."""
    ROLLED_BACK = "rolled_back"
    """Was active and taken out by a rollback."""
    WITHDRAWN = "withdrawn"
    """A candidate that will never be used."""


class SkillVersion(CoreModel):
    # content is hashed byte for byte: no whitespace is stripped from it
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=False)

    name: NonEmptyStr
    version: NonEmptyStr
    content_hash: NonEmptyStr
    """sha256 of ``content`` as UTF-8: what a model was given."""
    description: str
    content: str
    """The whole SKILL.md."""
    status: SkillStatus
    registered_at: AwareDatetime
    registered_by: NonEmptyStr
    activated_at: AwareDatetime | None = None
    """When it last became active."""
    retired_at: AwareDatetime | None = None
    eval_scores: dict[str, float] = Field(default_factory=dict)
    """Metric -> value from its latest eval run (e.g. accuracy, cost per answer)."""
    evaluated_at: AwareDatetime | None = None
    eval_run: str = ""
    """Which eval run the scores come from (a report, a recorded-marker)."""

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"


@runtime_checkable
class SkillStore(Protocol):
    async def add(self, version: SkillVersion) -> None:
        """Register a new version; one already stored is refused (``ConflictError``)."""
        ...

    async def get(self, name: str, version: str) -> SkillVersion | None: ...

    async def versions(self, name: str) -> list[SkillVersion]:
        """Every version of ``name``, oldest registered first."""
        ...

    async def names(self) -> list[str]:
        """Every skill with a registered version, by name."""
        ...

    async def apply(self, changes: Sequence[tuple[SkillVersion, SkillStatus]]) -> None:
        """Replace each stored version with the given record, all or none, but only if each
        is still in the status paired with it (``ConcurrencyConflictError`` otherwise). Two
        active versions of one skill are refused (``ConflictError``)."""
        ...
