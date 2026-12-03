"""Builds ``Settings`` from an env file plus the process environment.

This is the only code in the repository that reads the environment (ruff TID251).

Precedence: process environment over the file, so production can inject the same keys from
the secret manager with no file at all. A key in the file that Settings does not know is an
error, so typos fail at startup instead of being ignored.
"""

import os
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, ValidationError
from pydantic_core import ErrorDetails

from harness.config.settings import SECTIONS, Settings, SourceSettings

ENV_FILE_KEY = "ENV_FILE"
DEFAULT_ENV_FILE = ".env"
SOURCE_IDS_KEY = "SOURCE_IDS"
SOURCE_KEY = re.compile(r"^SOURCE__([A-Z0-9]+(?:_[A-Z0-9]+)*)__([A-Z0-9_]+)$")


class SettingsError(RuntimeError):
    """Raised at startup when settings are missing, unknown or invalid. Never echoes values."""


def _aliases(model: type[BaseModel]) -> list[str]:
    return [field.alias or name for name, field in model.model_fields.items()]


def static_keys() -> frozenset[str]:
    """Every fixed key Settings reads (``SOURCE__<ID>__*`` blocks are listed by ``source_keys``)."""
    keys = {alias for model in SECTIONS.values() for alias in _aliases(model)}
    return frozenset({*keys, SOURCE_IDS_KEY})


def source_keys(source_id: str) -> frozenset[str]:
    return frozenset(f"SOURCE__{source_id.upper()}__{f}" for f in _aliases(SourceSettings))


def read_env_file(path: Path) -> dict[str, str]:
    return {key: value or "" for key, value in dotenv_values(path).items()}


def _resolve_file(env_file: Path | str | None, environ: Mapping[str, str]) -> Path | None:
    if env_file is not None:
        path, explicit = Path(env_file), True
    else:
        path, explicit = Path(environ.get(ENV_FILE_KEY, DEFAULT_ENV_FILE)), ENV_FILE_KEY in environ
    if path.is_file():
        return path
    if explicit:
        raise SettingsError(f"env file {path} does not exist")
    return None


def _describe(error: ErrorDetails) -> str:
    """One line per problem, naming the env key. Input values are never included."""
    loc, message = error["loc"], error["msg"].removeprefix("Value error, ")
    if not loc:  # cross-section rule; its message names the keys
        return message
    if loc[0] == "sources" and len(loc) >= 3:  # ("sources", id, FIELD)
        key = f"SOURCE__{str(loc[1]).upper()}__{loc[2]}"
    elif len(loc) >= 2:  # (section, KEY)
        key = str(loc[1])
    else:  # section-level rule, e.g. ("llm",)
        return message
    return f"{key}: {message}"


RECORDING_KEYS = ("LLM_MODE", "LLM_API_KEY")


def recording_environ() -> dict[str, str]:
    """The process environment's LLM mode and key only: lets tests built on a fixed settings
    file switch to ``record`` under ``make record`` while ignoring everything else."""
    return {k: os.environ[k] for k in RECORDING_KEYS if os.environ.get(k)}


def load_settings(
    env_file: Path | str | None = None, environ: Mapping[str, str] | None = None
) -> Settings:
    """Load and validate settings; raise ``SettingsError`` listing every problem by key."""
    env = os.environ if environ is None else environ
    path = _resolve_file(env_file, env)
    origin = str(path) if path else "the process environment"
    known = static_keys()

    file_values = read_env_file(path) if path else {}
    unknown = sorted(
        k for k in file_values if k not in known and k != ENV_FILE_KEY and not SOURCE_KEY.match(k)
    )
    if unknown:
        raise SettingsError(f"unknown keys in {origin}: {', '.join(unknown)}")

    values = dict(file_values)
    values.update({k: v for k, v in env.items() if k in known or SOURCE_KEY.match(k)})
    if path is None and not values:
        raise SettingsError(
            f"no settings found: there is no {DEFAULT_ENV_FILE} in {Path.cwd()} and none are set "
            f"in the environment. Copy .env.example to {DEFAULT_ENV_FILE} and fill in the values "
            f"marked REQUIRED, or point {ENV_FILE_KEY} at a settings file."
        )

    data: dict[str, object] = {
        name: {alias: values[alias] for alias in _aliases(model) if alias in values}
        for name, model in SECTIONS.items()
    }
    problems: list[str] = []
    source_ids = [s.strip() for s in values.get(SOURCE_IDS_KEY, "").split(",") if s.strip()]
    if SOURCE_IDS_KEY not in values:
        problems.append(f"{SOURCE_IDS_KEY}: Field required")
    blocks: dict[str, dict[str, str]] = {sid: {} for sid in source_ids}
    for key, value in values.items():
        match = SOURCE_KEY.match(key)
        if not match:
            continue
        source_id, field = match.group(1).lower(), match.group(2)
        if source_id not in blocks:
            problems.append(f"{key}: source {source_id!r} is not listed in {SOURCE_IDS_KEY}")
            continue
        blocks[source_id][field] = value
    data["sources"] = blocks

    try:
        settings = Settings.model_validate(data)
    except ValidationError as exc:
        problems.extend(_describe(e) for e in exc.errors())
    if problems:
        raise SettingsError(f"invalid settings from {origin}:\n  " + "\n  ".join(problems))
    return settings


@lru_cache
def get_settings() -> Settings:
    """The process-wide settings, loaded once from ``ENV_FILE`` (default ``.env``)."""
    return load_settings()
