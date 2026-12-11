"""ConfigurationService: saved values as events, validated, audited; what's pending until
a restart; and with_saved, which applies them when a process starts."""

from datetime import UTC, datetime

import pytest

from harness.config import Settings, apply_overrides
from harness.configuration import (
    CONFIG_STREAM,
    ConfigurationService,
    InvalidSettingError,
    SettingsBook,
    with_saved,
)
from harness.core import FakeClock, InMemoryStores, NotFoundError, Principal, PrincipalKind, Role

CLOCK = FakeClock(datetime(2026, 12, 10, 9, 30, tzinfo=UTC))
ADA = Principal(
    subject_id="u-ada", kind=PrincipalKind.USER, display_name="Ada", roles=frozenset({Role.ADMIN})
)


def service(
    settings: Settings, stores: InMemoryStores, running: Settings | None = None
) -> ConfigurationService:
    return ConfigurationService(
        SettingsBook(stores.events, CLOCK),
        stores.audit,
        CLOCK,
        base=settings,
        running=running or settings,
        persistent=True,
    )


async def test_the_view_lists_every_category_with_env_values(settings: Settings) -> None:
    view = await service(settings, InMemoryStores()).view()
    assert view.pending_restart == 0
    answers = next(c for c in view.categories if c.id == "answers")
    rows = next(s for s in answers.settings if s.spec.key == "QUERY_MAX_ROWS")
    assert rows.env_value == rows.running_value == str(settings.query.max_rows)
    assert rows.saved_value is None
    assert not rows.pending_restart


async def test_a_saved_value_is_pending_until_restart_audited_and_kept(
    settings: Settings,
) -> None:
    stores = InMemoryStores()
    config = service(settings, stores)
    saved = await config.set("QUERY_MAX_ROWS", " 500 ", ADA, note="smaller answers")
    assert (saved.saved_value, saved.pending_restart) == ("500", True)
    assert (saved.changed_by, saved.changed_at) == ("Ada", CLOCK.now())
    assert (await config.view()).pending_restart == 1

    (event,) = await stores.events.read(CONFIG_STREAM)
    assert event.type == "config.set"
    assert event.actor_id == "user:u-ada"
    (entry,) = await stores.audit.entries(subject="config:QUERY_MAX_ROWS")
    assert entry.details == {"before": None, "after": "500"}
    assert entry.note == "smaller answers"

    restarted = apply_overrides(settings, {"QUERY_MAX_ROWS": "500"})
    after = await service(settings, stores, restarted).setting("QUERY_MAX_ROWS")
    assert (after.running_value, after.pending_restart) == ("500", False)


async def test_saving_the_running_value_in_another_spelling_isnt_pending(
    settings: Settings,
) -> None:
    config = service(settings, InMemoryStores())
    flag = "false" if settings.query.l2_enabled else "true"
    view = await config.set("QUERY_L2_ENABLED", flag.upper(), ADA)
    assert view.pending_restart
    same = "TRUE" if settings.query.l2_enabled else "FALSE"
    assert not (await config.set("QUERY_L2_ENABLED", same, ADA)).pending_restart


async def test_reset_returns_to_env_and_is_recorded(settings: Settings) -> None:
    stores = InMemoryStores()
    config = service(settings, stores)
    await config.set("UI_PAGE_SIZE", "50", ADA)
    reset = await config.reset("UI_PAGE_SIZE", ADA, note="back to default")
    assert reset.saved_value is None
    assert not reset.pending_restart
    history = await config.history("UI_PAGE_SIZE")
    assert [(c.value, c.note) for c in history] == [(None, "back to default"), ("50", "")]
    actions = [e.action for e in await stores.audit.entries(subject="config:UI_PAGE_SIZE")]
    assert actions == ["config.reset", "config.set"]
    # nothing saved: a reset records nothing
    await config.reset("UI_PAGE_SIZE", ADA)
    assert len(await stores.events.read(CONFIG_STREAM)) == 2


async def test_invalid_values_are_refused_and_nothing_is_saved(settings: Settings) -> None:
    stores = InMemoryStores()
    config = service(settings, stores)
    with pytest.raises(InvalidSettingError, match="QUERY_MAX_ROWS"):
        await config.set("QUERY_MAX_ROWS", "0", ADA)
    with pytest.raises(InvalidSettingError):
        await config.set("AUTH_SESSION_MAX_HOURS", "0.5", ADA)
    assert not await stores.events.read(CONFIG_STREAM)


@pytest.mark.parametrize("key", ["LLM_API_KEY", "META_DB_HOST", "UI_FEATURES", "NOPE"])
async def test_only_tunable_settings_can_change(settings: Settings, key: str) -> None:
    with pytest.raises(NotFoundError):
        await service(settings, InMemoryStores()).set(key, "x", ADA)


def test_with_saved_applies_what_validates_and_skips_the_rest(settings: Settings) -> None:
    applied, skipped = with_saved(
        settings,
        {"QUERY_MAX_ROWS": "500", "UI_PAGE_SIZE": "0", "LLM_API_KEY": "sk", "GONE_KEY": "1"},
    )
    assert applied.query.max_rows == 500
    assert applied.ui.page_size == settings.ui.page_size
    assert set(skipped) == {"UI_PAGE_SIZE", "LLM_API_KEY", "GONE_KEY"}
    assert "UI_PAGE_SIZE" in skipped["UI_PAGE_SIZE"]
