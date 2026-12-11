"""Values saved from the Configuration page, read once when a process starts (the API, each
worker, Beat) and applied over ``.env``. A process started before a change keeps its value
until it restarts."""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor

from app.stores import build_stores
from harness.config import Settings
from harness.configuration import SettingsBook, with_saved
from harness.core import SystemClock

log = logging.getLogger(__name__)


def persistent(settings: Settings) -> bool:
    """Whether saved values survive a restart (not with the in-memory metadata store)."""
    return settings.stores.meta_db_adapter != "memory"


async def read_saved(settings: Settings) -> dict[str, str]:
    stores = build_stores(settings)
    await stores.open()
    try:
        return await SettingsBook(stores.events, SystemClock()).saved()
    finally:
        await stores.close()


def settings_with_saved(base: Settings) -> Settings:
    """``base`` with the saved values applied. If the metadata store can't be read, ``base``
    as it is, with a warning: the process starts on .env alone rather than not at all."""
    if not persistent(base):
        return base
    try:
        # its own thread and loop: callers may already be inside one (uvicorn's import)
        with ThreadPoolExecutor(max_workers=1) as pool:
            saved = pool.submit(asyncio.run, read_saved(base)).result()
    except Exception as exc:
        log.warning("saved settings not applied, starting on .env alone: %s", type(exc).__name__)
        return base
    settings, skipped = with_saved(base, saved)
    for key, why in sorted(skipped.items()):
        log.warning("saved setting %s not applied: %s", key, why)
    applied = sorted(set(saved) - set(skipped))
    if applied:
        log.info("applied %d saved setting(s): %s", len(applied), ", ".join(applied))
    return settings
