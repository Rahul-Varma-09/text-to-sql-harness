"""In-memory SemanticStore."""

from harness.core.semantic_model import Entity, SemanticModel, Vocabulary


class InMemorySemanticStore:
    def __init__(self, model: SemanticModel | None = None) -> None:
        model = model or SemanticModel()
        self._entities = {e.name: e for e in model.entities}
        self._vocabulary = model.vocabulary

    async def load(self) -> SemanticModel:
        return SemanticModel(
            entities=tuple(sorted(self._entities.values(), key=lambda e: e.name)),
            vocabulary=self._vocabulary,
        )

    async def put_entity(self, entity: Entity) -> None:
        self._entities[entity.name] = entity

    async def delete_entity(self, name: str) -> bool:
        return self._entities.pop(name, None) is not None

    async def put_vocabulary(self, vocabulary: Vocabulary) -> None:
        self._vocabulary = vocabulary
