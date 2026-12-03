"""The semantic store port (P2.5): where the semantic model lives. The in-house store is the
source of truth; Cube models are generated from it (P2.13)."""

from typing import Protocol, runtime_checkable

from harness.core.semantic_model import Entity, SemanticModel, Vocabulary


@runtime_checkable
class SemanticStore(Protocol):
    async def load(self) -> SemanticModel:
        """The whole model: every entity (by name) and the vocabulary."""
        ...

    async def put_entity(self, entity: Entity) -> None:
        """Create or replace the entity with this name."""
        ...

    async def delete_entity(self, name: str) -> bool:
        """False when there was no such entity."""
        ...

    async def put_vocabulary(self, vocabulary: Vocabulary) -> None: ...
