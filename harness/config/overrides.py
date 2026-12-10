"""Overrides: values for some keys kept outside ``.env`` (the Configuration page keeps them in
the metadata store), applied on top of loaded settings with the same validation."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, SecretStr, ValidationError
from pydantic.fields import FieldInfo

from harness.config.loader import SettingsError, is_secret_key
from harness.config.settings import SECTIONS, Settings


@dataclass(frozen=True)
class KeyField:
    """Where a settings key lives: its section, field name and field."""

    key: str
    section: str
    name: str
    field: FieldInfo


def _index() -> dict[str, KeyField]:
    found: dict[str, KeyField] = {}
    for section, model in SECTIONS.items():
        for name, field in model.model_fields.items():
            key = field.alias or name
            found[key] = KeyField(key, section, name, field)
    return found


KEY_FIELDS: Mapping[str, KeyField] = _index()
"""Every fixed key (not ``SOURCE__*``) by name."""


def env_value(value: object) -> str:
    """``value`` as it would be written in ``.env``: booleans lower case, sequences comma
    separated, None empty. Secrets are never rendered."""
    if value is None:
        return ""
    if isinstance(value, SecretStr):
        raise ValueError("secrets are never rendered")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, (tuple, list, frozenset, set)):
        return ",".join(env_value(v) for v in value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float) and value.is_integer():
        return str(int(value)) if abs(value) < 1e15 else str(value)
    return str(value)


def current_value(settings: Settings, key: str) -> str:
    """The ``.env`` form of ``key``'s value in ``settings``."""
    spot = KEY_FIELDS[key]
    return env_value(getattr(getattr(settings, spot.section), spot.name))


def apply_overrides(settings: Settings, overrides: Mapping[str, str]) -> Settings:
    """``settings`` with ``overrides`` (key -> ``.env`` text) in place, validated exactly as
    if they had been in ``.env``: every section touched is validated again, then the whole.
    Raises ``SettingsError`` naming each bad key; secrets can't be overridden."""
    problems: list[str] = []
    by_section: dict[str, dict[str, str]] = {}
    for key, value in overrides.items():
        if key not in KEY_FIELDS:
            problems.append(f"{key}: not a settings key")
        elif is_secret_key(key):
            problems.append(f"{key}: secrets stay in .env and can't be overridden")
        else:
            by_section.setdefault(KEY_FIELDS[key].section, {})[key] = value
    if problems:
        raise SettingsError("invalid overrides:\n  " + "\n  ".join(problems))
    if not by_section:
        return settings
    sections: dict[str, Any] = {name: getattr(settings, name) for name in Settings.model_fields}
    for name, values in by_section.items():
        current: BaseModel = sections[name]
        data = current.model_dump(by_alias=True) | values
        try:
            sections[name] = type(current).model_validate(data)
        except ValidationError as exc:
            problems.extend(_messages(exc))
    if problems:
        raise SettingsError("invalid overrides:\n  " + "\n  ".join(problems))
    try:
        return Settings.model_validate(sections)
    except ValidationError as exc:
        raise SettingsError("invalid overrides:\n  " + "\n  ".join(_messages(exc))) from exc


def _messages(exc: ValidationError) -> list[str]:
    out = []
    for error in exc.errors():
        loc = [str(part) for part in error["loc"] if isinstance(part, str)]
        key = next((part for part in reversed(loc) if part in KEY_FIELDS), None)
        message = error["msg"].removeprefix("Value error, ")
        out.append(f"{key}: {message}" if key else message)
    return out
