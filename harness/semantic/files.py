"""The semantic store as YAML files: the source of truth people can read, diff and review.

Layout under ``SEMANTIC_STORE_DIR``::

    <source_id>/<entity>.yaml     one entity each; the file name is the entity name
    vocabulary.yaml               business term -> entity or member

Writes go to a temporary file first and are renamed into place, so a reader never sees half
a file. Defaults are left out of what is written, so files stay short.

Reading parses with libyaml when PyYAML has it, and the parsed model is kept until a file in
the store changes (its size, modification time or inode), so the many reads a page or a
certification makes cost a ``stat`` per file, not a parse. Files edited outside the API are
still picked up on the next read.
"""

import asyncio
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml
from pydantic import ValidationError

from harness.core import Entity, SemanticModel, Vocabulary

VOCABULARY_FILE = "vocabulary.yaml"


class SemanticFileError(ValueError):
    """A file in the store can't be read as what its place says it is."""


def _dump(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp"
    ) as handle:
        handle.write(text)
        temporary = Path(handle.name)
    os.replace(temporary, path)


_LOADER: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
"""libyaml's loader when PyYAML was built with it: the same safe subset, several times faster."""

Signature = tuple[tuple[str, int, int, int], ...]


def _read(path: Path) -> Any:
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_LOADER) or {}  # noqa: S506
    except yaml.YAMLError as exc:
        raise SemanticFileError(f"{path.name}: not valid YAML: {exc}") from exc


class YamlSemanticStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._cached: tuple[Signature, SemanticModel] | None = None

    def _signature(self) -> Signature:
        """What the store holds on disk now: each file's place, size, mtime and inode."""
        if not self.directory.is_dir():
            return ()
        paths = sorted(self.directory.glob("*/*.yaml"))
        vocabulary_path = self.directory / VOCABULARY_FILE
        if vocabulary_path.is_file():
            paths.append(vocabulary_path)
        found = []
        for path in paths:
            try:
                stat = path.stat()
            except FileNotFoundError:  # removed while listing: the next read sees it gone
                continue
            found.append((str(path), stat.st_size, stat.st_mtime_ns, stat.st_ino))
        return tuple(found)

    def _load_cached(self) -> SemanticModel:
        signature = self._signature()
        if self._cached is not None and self._cached[0] == signature:
            return self._cached[1]
        model = self._load()
        self._cached = (signature, model)
        return model

    def _entity_path(self, entity: Entity) -> Path:
        return self.directory / entity.source / f"{entity.name}.yaml"

    def _load(self) -> SemanticModel:
        entities = []
        if self.directory.is_dir():
            for path in sorted(self.directory.glob("*/*.yaml")):
                where = f"{path.parent.name}/{path.name}"
                try:
                    entity = Entity.model_validate(_read(path))
                except ValidationError as exc:
                    raise SemanticFileError(f"{where}: {exc}") from exc
                if (entity.source, entity.name) != (path.parent.name, path.stem):
                    raise SemanticFileError(
                        f"{where}: holds entity {entity.name!r} of source {entity.source!r}; "
                        f"it belongs at {entity.source}/{entity.name}.yaml"
                    )
                entities.append(entity)
        vocabulary_path = self.directory / VOCABULARY_FILE
        vocabulary = Vocabulary()
        if vocabulary_path.is_file():
            try:
                vocabulary = Vocabulary.model_validate(_read(vocabulary_path))
            except ValidationError as exc:
                raise SemanticFileError(f"{VOCABULARY_FILE}: {exc}") from exc
        return SemanticModel(
            entities=tuple(sorted(entities, key=lambda e: e.name)), vocabulary=vocabulary
        )

    async def load(self) -> SemanticModel:
        return await asyncio.to_thread(self._load_cached)

    async def put_entity(self, entity: Entity) -> None:
        def write() -> None:
            for old in self.directory.glob(f"*/{entity.name}.yaml"):
                if old != self._entity_path(entity):
                    old.unlink()  # the entity moved to another source
            _write(
                self._entity_path(entity),
                _dump(entity.model_dump(mode="json", exclude_defaults=True)),
            )

        await asyncio.to_thread(write)

    async def delete_entity(self, name: str) -> bool:
        def remove() -> bool:
            found = list(self.directory.glob(f"*/{name}.yaml")) if self.directory.is_dir() else []
            for path in found:
                path.unlink()
            return bool(found)

        return await asyncio.to_thread(remove)

    async def put_vocabulary(self, vocabulary: Vocabulary) -> None:
        await asyncio.to_thread(
            _write, self.directory / VOCABULARY_FILE, _dump(vocabulary.model_dump(mode="json"))
        )
