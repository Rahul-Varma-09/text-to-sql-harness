"""Load a pinned skill from ``SKILLS_DIR`` (P3.4; the registry with promote and rollback is
P9.1). A skill is a folder with a ``SKILL.md`` in the Agent Skills format: YAML frontmatter
(``name``, ``description``, ``metadata.version``) and Markdown instructions. Only the pinned
version loads; the content hash identifies exactly what a model was given."""

import hashlib
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Final

import yaml

from harness.core import CoreModel, HarnessError

SKILL_FILE: Final = "SKILL.md"
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.DOTALL)
_PIN = re.compile(r"^([a-z0-9]+(?:-[a-z0-9]+)*)@(\d+\.\d+\.\d+)$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


class SkillError(HarnessError):
    """A skill is missing, malformed, or not the pinned version."""


class Skill(CoreModel):
    name: str
    version: str
    description: str
    instructions: str
    """The Markdown body: what the model is told."""
    content_hash: str
    """sha256 of the whole SKILL.md."""

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"


def parse_pins(pins: Iterable[str]) -> dict[str, str]:
    """``name@x.y.z`` entries to ``{name: version}``; a skill may be pinned once."""
    parsed: dict[str, str] = {}
    for pin in pins:
        match = _PIN.match(pin.strip())
        if match is None:
            raise SkillError(f"skill pin {pin!r} is not name@major.minor.patch")
        name, version = match.groups()
        if name in parsed:
            raise SkillError(f"skill {name} is pinned twice")
        parsed[name] = version
    return parsed


def parse_skill(raw: bytes, where: str, *, name: str | None = None) -> Skill:
    """A SKILL.md's contents as a ``Skill``; ``name``, when given, must match its frontmatter."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillError(f"{where}: not UTF-8 text") from exc
    match = _FRONTMATTER.match(text.replace("\r\n", "\n"))
    if match is None:
        raise SkillError(f"{where}: no YAML frontmatter between --- lines")
    try:
        front = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise SkillError(f"{where}: frontmatter is not valid YAML: {exc}") from exc
    if not isinstance(front, dict):
        raise SkillError(f"{where}: frontmatter must be a mapping")
    found = front.get("name")
    if not isinstance(found, str) or not found:
        raise SkillError(f"{where}: name is required")
    if name is not None and found != name:
        raise SkillError(f"{where}: name {found!r} does not match the folder {name}")
    description = front.get("description")
    if not isinstance(description, str) or not description.strip():
        raise SkillError(f"{where}: description is required")
    metadata = front.get("metadata")
    version = metadata.get("version") if isinstance(metadata, dict) else None
    if not isinstance(version, str) or not _VERSION.match(version):
        raise SkillError(f"{where}: metadata.version must be major.minor.patch, got {version!r}")
    instructions = match.group(2).strip()
    if not instructions:
        raise SkillError(f"{where}: no instructions after the frontmatter")
    return Skill(
        name=found,
        version=version,
        description=description.strip(),
        instructions=instructions,
        content_hash=content_hash(raw),
    )


def content_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_skill(skills_dir: Path, name: str, pins: Mapping[str, str]) -> Skill:
    if name not in pins:
        raise SkillError(f"skill {name} is not pinned in SKILLS_PINNED")
    path = skills_dir / name / SKILL_FILE
    if not path.is_file():
        raise SkillError(f"no {SKILL_FILE} for skill {name} under {skills_dir}")
    skill = parse_skill(path.read_bytes(), str(path), name=name)
    if skill.version != pins[name]:
        raise SkillError(f"{path}: version {skill.version!r}, but {name}@{pins[name]} is pinned")
    return skill
