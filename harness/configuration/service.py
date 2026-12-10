"""Values saved from the Configuration page: events on ``config:settings`` (who set what,
when, why), audited, applied over ``.env`` when the API and workers start."""

from collections.abc import Mapping
from datetime import datetime
from typing import Final
from uuid import uuid4

from pydantic import JsonValue

from harness.config import Settings, SettingsError, apply_overrides, current_value
from harness.configuration.catalog import CATEGORIES, TUNABLE, SettingSpec, spec_of
from harness.core import (
    AuditEntry,
    AuditLog,
    Clock,
    CoreModel,
    EventDraft,
    EventStore,
    NotFoundError,
    Principal,
)

CONFIG_STREAM: Final = "config:settings"
SET: Final = "config.set"
RESET: Final = "config.reset"


class InvalidSettingError(ValueError):
    """A value the settings would refuse; the message names the key and why."""


class SettingChange(CoreModel):
    key: str
    value: str | None
    """None: reset to the value in .env."""
    actor: str
    by: str
    at: datetime
    note: str = ""


class SettingView(CoreModel):
    spec: SettingSpec
    env_value: str
    """What .env (or the process environment) says."""
    saved_value: str | None
    """Saved here; None when .env's value applies."""
    running_value: str
    """What this process started with."""
    pending_restart: bool
    """The value saved (or .env's, after a reset) differs from the running one."""
    changed_by: str | None = None
    changed_at: datetime | None = None


class CategoryView(CoreModel):
    id: str
    title: str
    description: str
    settings: tuple[SettingView, ...]


class ConfigurationView(CoreModel):
    categories: tuple[CategoryView, ...]
    persistent: bool
    """False with an in-memory metadata store: saved values are lost on restart."""
    pending_restart: int
    """Settings whose saved value differs from the running one."""


class SettingsBook:
    """Saved values as events: ``config.set`` ``{key, value}``, ``config.reset`` ``{key}``."""

    def __init__(self, events: EventStore, clock: Clock) -> None:
        self._events = events
        self._clock = clock

    async def changes(self) -> list[SettingChange]:
        out = []
        for event in await self._events.read(CONFIG_STREAM):
            payload = event.payload
            value = payload.get("value") if event.type == SET else None
            out.append(
                SettingChange(
                    key=str(payload["key"]),
                    value=None if value is None else str(value),
                    actor=event.actor_id,
                    by=str(payload.get("by") or event.actor_id),
                    at=event.occurred_at,
                    note=str(payload.get("note") or ""),
                )
            )
        return out

    async def saved(self) -> dict[str, str]:
        """Key -> saved value, latest change winning; reset keys are left out."""
        values: dict[str, str] = {}
        for change in await self.changes():
            if change.value is None:
                values.pop(change.key, None)
            else:
                values[change.key] = change.value
        return values

    async def record(self, actor: Principal, key: str, value: str | None, note: str) -> None:
        payload: dict[str, JsonValue] = {"key": key, "by": actor.display_name, "note": note}
        if value is not None:
            payload["value"] = value
        await self._events.append(
            CONFIG_STREAM,
            [
                EventDraft(
                    type=SET if value is not None else RESET,
                    actor_id=f"user:{actor.subject_id}",
                    occurred_at=self._clock.now(),
                    payload=payload,
                )
            ],
        )


def with_saved(base: Settings, saved: Mapping[str, str]) -> tuple[Settings, dict[str, str]]:
    """``base`` with every saved tunable value that still validates; returns the settings and
    the values skipped with why (a key no longer tunable, or a value .env now contradicts)."""
    usable = {k: v for k, v in saved.items() if k in TUNABLE}
    skipped = {k: "not a tunable setting" for k in saved if k not in TUNABLE}
    try:
        return apply_overrides(base, usable), skipped
    except SettingsError:
        pass
    applied: dict[str, str] = {}
    for key, value in sorted(usable.items()):
        try:
            apply_overrides(base, applied | {key: value})
        except SettingsError as exc:
            skipped[key] = str(exc).split("\n", 1)[-1].strip()
        else:
            applied[key] = value
    return apply_overrides(base, applied), skipped


class ConfigurationService:
    def __init__(
        self,
        book: SettingsBook,
        audit: AuditLog,
        clock: Clock,
        *,
        base: Settings,
        running: Settings,
        persistent: bool,
    ) -> None:
        self._book = book
        self._audit = audit
        self._clock = clock
        self._base = base
        self._running = running
        self._persistent = persistent

    async def view(self) -> ConfigurationView:
        changes = await self._book.changes()
        saved = await self._book.saved()
        last = {c.key: c for c in changes}
        effective, _ = with_saved(self._base, saved)
        categories = []
        pending = 0
        for category in CATEGORIES:
            views = []
            for key in category.keys:
                view = self._setting(key, effective, saved.get(key), last.get(key))
                pending += view.pending_restart
                views.append(view)
            categories.append(
                CategoryView(
                    id=category.id,
                    title=category.title,
                    description=category.description,
                    settings=tuple(views),
                )
            )
        return ConfigurationView(
            categories=tuple(categories), persistent=self._persistent, pending_restart=pending
        )

    async def history(self, key: str | None = None, limit: int = 100) -> list[SettingChange]:
        changes = [c for c in await self._book.changes() if key is None or c.key == key]
        return list(reversed(changes))[:limit]

    async def set(self, key: str, value: str, actor: Principal, note: str = "") -> SettingView:
        self._tunable(key)
        value = value.strip()
        saved = await self._book.saved()
        self._validate(saved | {key: value})
        await self._book.record(actor, key, value, note.strip())
        await self._audit_change(actor, key, saved.get(key), value, note)
        return await self.setting(key)

    async def reset(self, key: str, actor: Principal, note: str = "") -> SettingView:
        self._tunable(key)
        saved = await self._book.saved()
        if key in saved:
            rest = {k: v for k, v in saved.items() if k != key}
            self._validate(rest)
            await self._book.record(actor, key, None, note.strip())
            await self._audit_change(actor, key, saved[key], None, note)
        return await self.setting(key)

    async def setting(self, key: str) -> SettingView:
        self._tunable(key)
        changes = [c for c in await self._book.changes() if c.key == key]
        saved = await self._book.saved()
        effective, _ = with_saved(self._base, saved)
        return self._setting(key, effective, saved.get(key), changes[-1] if changes else None)

    def _setting(
        self, key: str, effective: Settings, saved: str | None, last: SettingChange | None
    ) -> SettingView:
        running = current_value(self._running, key)
        return SettingView(
            spec=spec_of(key),
            env_value=current_value(self._base, key),
            saved_value=saved,
            running_value=running,
            pending_restart=current_value(effective, key) != running,
            changed_by=last.by if last else None,
            changed_at=last.at if last else None,
        )

    def _validate(self, saved: Mapping[str, str]) -> None:
        try:
            apply_overrides(self._base, saved)
        except SettingsError as exc:
            raise InvalidSettingError(str(exc).split("\n", 1)[-1].strip()) from exc

    def _tunable(self, key: str) -> None:
        if key not in TUNABLE:
            raise NotFoundError(f"{key} is not a setting the Configuration page can change")

    async def _audit_change(
        self, actor: Principal, key: str, before: str | None, after: str | None, note: str
    ) -> None:
        await self._audit.record(
            AuditEntry(
                entry_id=f"audit-{uuid4().hex}",
                at=self._clock.now(),
                actor=f"user:{actor.subject_id}",
                action=SET if after is not None else RESET,
                subject=f"config:{key}",
                details={"before": before, "after": after},
                note=note.strip(),
            )
        )
