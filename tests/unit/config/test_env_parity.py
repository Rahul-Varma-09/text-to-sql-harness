"""Every Settings field has a key in each committed env file, and every key has a field."""

from pathlib import Path

import pytest

from harness.config import read_env_file, source_keys, static_keys

REPO_ROOT = Path(__file__).resolve().parents[3]
COMMITTED_ENV_FILES = [".env.example", ".env.test", ".env.integration"]


def _expected_keys(values: dict[str, str]) -> set[str]:
    ids = [s.strip() for s in values.get("SOURCE_IDS", "").split(",") if s.strip()]
    expected = set(static_keys())
    for source_id in ids:
        expected |= source_keys(source_id)
    return expected


@pytest.mark.parametrize("name", COMMITTED_ENV_FILES)
def test_every_setting_has_a_key(name: str) -> None:
    keys = set(read_env_file(REPO_ROOT / name))
    missing = _expected_keys(read_env_file(REPO_ROOT / name)) - keys
    assert not missing, f"{name} lacks keys that Settings reads: {sorted(missing)}"


@pytest.mark.parametrize("name", COMMITTED_ENV_FILES)
def test_every_key_has_a_setting(name: str) -> None:
    values = read_env_file(REPO_ROOT / name)
    extra = set(values) - _expected_keys(values)
    assert not extra, f"{name} has keys that no setting reads: {sorted(extra)}"
