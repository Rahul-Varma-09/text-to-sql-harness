"""apply_overrides: saved values validated exactly as .env's would be."""

import pytest

from harness.config import Settings, SettingsError, apply_overrides, current_value, env_value


def test_overrides_replace_values_and_keep_the_rest(settings: Settings) -> None:
    changed = apply_overrides(settings, {"QUERY_MAX_ROWS": "500", "UI_APP_TITLE": "AELIS"})
    assert changed.query.max_rows == 500
    assert changed.ui.app_title == "AELIS"
    assert changed.query.max_question_chars == settings.query.max_question_chars
    assert changed.llm == settings.llm


def test_values_are_parsed_as_in_env(settings: Settings) -> None:
    changed = apply_overrides(
        settings, {"QUERY_L2_ENABLED": "false", "GOV_APPROVER_ROLES": "approver, admin"}
    )
    assert changed.query.l2_enabled is False
    assert changed.governance.approver_roles == ("approver", "admin")
    assert current_value(changed, "GOV_APPROVER_ROLES") == "approver,admin"


def test_no_overrides_is_the_same_settings(settings: Settings) -> None:
    assert apply_overrides(settings, {}) is settings


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"QUERY_MAX_ROWS": "-1"}, "QUERY_MAX_ROWS"),
        ({"QUERY_MAX_ROWS": "lots"}, "QUERY_MAX_ROWS"),
        ({"UI_CHART_RENDERER": "d3"}, "UI_CHART_RENDERER"),
        ({"NOT_A_KEY": "1"}, "NOT_A_KEY: not a settings key"),
        ({"LLM_API_KEY": "sk-x"}, "secrets stay in .env"),
    ],
)
def test_bad_values_are_refused_by_key(
    settings: Settings, overrides: dict[str, str], message: str
) -> None:
    with pytest.raises(SettingsError, match=message):
        apply_overrides(settings, overrides)


def test_rules_across_keys_still_hold(settings: Settings) -> None:
    """A session's longest life must exceed its re-validation interval, whichever side
    changes."""
    with pytest.raises(SettingsError):
        apply_overrides(settings, {"AUTH_SESSION_MAX_HOURS": "1", "AUTH_SESSION_HOURS": "2"})


@pytest.mark.parametrize(
    ("value", "text"),
    [(True, "true"), (None, ""), (("a", "b"), "a,b"), (2.0, "2"), (0.25, "0.25"), (15000, "15000")],
)
def test_env_value_renders_like_env(value: object, text: str) -> None:
    assert env_value(value) == text
