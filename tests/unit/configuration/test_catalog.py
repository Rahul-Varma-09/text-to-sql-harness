"""The catalog: only real, non-secret keys, each once, each explained."""

import pytest

from harness.config import KEY_FIELDS, is_secret_key
from harness.configuration import CATEGORIES, TUNABLE, spec_of

WIRING = ("url", "host", "port", "user", "password", "dir", "file", "adapter", "model", "key")
"""Field names of connections, paths and adapters: deployment wiring, kept in .env."""


def test_every_key_is_a_real_setting_listed_once() -> None:
    keys = [k for c in CATEGORIES for k in c.keys]
    assert len(keys) == len(set(keys)) == len(TUNABLE)
    assert set(keys) <= set(KEY_FIELDS)
    assert len({c.id for c in CATEGORIES}) == len(CATEGORIES)


@pytest.mark.parametrize("key", sorted(TUNABLE))
def test_no_secret_or_wiring_is_tunable(key: str) -> None:
    assert not is_secret_key(key)
    field = KEY_FIELDS[key]
    assert not field.name.endswith(WIRING)
    assert field.section not in ("routes", "ui_routes")


@pytest.mark.parametrize("key", sorted(TUNABLE))
def test_every_setting_says_what_it_does(key: str) -> None:
    spec = spec_of(key)
    assert spec.description
    assert spec.label


def test_kinds_units_and_bounds_come_from_the_settings() -> None:
    chart = spec_of("UI_CHART_RENDERER")
    assert (chart.kind, chart.options) == ("choice", ("chartjs", "uplot"))
    timeout = spec_of("QUERY_L2_TIMEOUT_S")
    assert (timeout.kind, timeout.label, timeout.unit) == ("number", "L2 timeout", "seconds")
    assert (timeout.minimum, timeout.exclusive_minimum) == (0, True)
    rate = spec_of("TRACE_SAMPLE_RATE")
    assert (rate.minimum, rate.maximum) == (0, 1)
    assert spec_of("QUERY_L2_ENABLED").kind == "boolean"
    assert spec_of("GOV_APPROVER_ROLES").kind == "list"
    schedule = spec_of("SEMANTIC_DRAFT_SCHEDULE_CRON")
    assert (schedule.kind, schedule.label) == ("schedule", "Draft schedule")
    assert spec_of("QUERY_CURRENCY_SYMBOL").optional
