"""P10.4 production profiles: secrets come from the secret manager (SECRETS_DIR files or the
environment) under the same keys as .env; production refuses secrets written in the env file
and refuses to start when a secret the configuration uses is missing. Messages name keys,
never values."""

from pathlib import Path

import pytest

from harness.config import (
    SettingsError,
    is_secret_key,
    load_settings,
    read_env_file,
    secret_keys,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
TEST_ENV = REPO_ROOT / ".env.test"

SECRETS = {
    "AUTH_PSEUDONYM_KEY": "j" * 40,
    "GOV_TOKEN_SIGNING_KEY": "g" * 40,
    "LLM_API_KEY": "llm-secret-value",
    "MEMORY_CACHE_URL": "redis://cache:6379/0",
}
PROD = {
    "APP_ENV": "prod",
    "LLM_MODE": "live",
    "LLM_SMALL_MODEL": "small",
    "LLM_FRONTIER_MODEL": "big",
    "GOV_DEFAULT": "deny",
    "AUTH_ADAPTER": "enterprise",
    "AUTH_LOGIN_URL": "https://auth.example.test/login",
    "AUTH_VALIDATE_URL": "https://auth.example.test/validate",
    "AUTH_LOGOUT_URL": "https://auth.example.test/logout",
    "AUTH_COOKIE_SECURE": "true",
}


def _profile(tmp_path: Path, **changes: str | None) -> Path:
    """.env.test as a production profile: every key, secrets left blank, `changes` applied."""
    values = {k: "" if is_secret_key(k) else v for k, v in read_env_file(TEST_ENV).items()}
    values.update(PROD)
    for key, value in changes.items():
        if value is None:
            values.pop(key, None)
        else:
            values[key] = value
    path = tmp_path / "prod.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return path


def _secrets_dir(tmp_path: Path, **secrets: str) -> Path:
    folder = tmp_path / "secrets"
    folder.mkdir()
    for key, value in secrets.items():
        (folder / key).write_text(value + "\n", encoding="utf-8")  # mounts often end in \n
    (folder / "..data").mkdir()  # a mounted volume's bookkeeping: skipped
    return folder


def _error(path: Path, environ: dict[str, str]) -> str:
    with pytest.raises(SettingsError) as info:
        load_settings(path, environ=environ)
    return str(info.value)


def test_secret_keys_are_the_secret_fields() -> None:
    assert {"AUTH_PSEUDONYM_KEY", "LLM_API_KEY", "META_DB_PASSWORD"} <= secret_keys()
    assert "APP_ENV" not in secret_keys()
    assert is_secret_key("SOURCE__DW_CH__PASSWORD")
    assert not is_secret_key("SOURCE__DW_CH__HOST")


def test_production_loads_secrets_from_the_secrets_dir(tmp_path: Path) -> None:
    folder = _secrets_dir(tmp_path, **SECRETS)
    settings = load_settings(_profile(tmp_path), environ={"SECRETS_DIR": str(folder)})
    assert settings.app.env == "prod"
    assert settings.llm.api_key is not None
    assert settings.llm.api_key.get_secret_value() == "llm-secret-value"  # newline dropped


def test_production_loads_secrets_from_the_environment(tmp_path: Path) -> None:
    settings = load_settings(_profile(tmp_path), environ=SECRETS)
    assert settings.auth.pseudonym_key.get_secret_value() == SECRETS["AUTH_PSEUDONYM_KEY"]


def test_a_missing_secret_fails_startup(tmp_path: Path) -> None:
    folder = _secrets_dir(
        tmp_path, **{k: v for k, v in SECRETS.items() if k != "AUTH_PSEUDONYM_KEY"}
    )
    message = _error(_profile(tmp_path), {"SECRETS_DIR": str(folder)})
    assert "AUTH_PSEUDONYM_KEY" in message


def test_a_secret_a_configured_connection_needs_fails_startup(tmp_path: Path) -> None:
    path = _profile(
        tmp_path,
        META_DB_ADAPTER="postgres",
        META_DB_HOST="meta.internal",
        META_DB_USER="t2s",
        META_DB_DATABASE="t2s_meta",
        CUBE_API_URL="http://cube:4000",
    )
    message = _error(path, SECRETS)
    assert "secrets the configuration uses are not set" in message
    assert "META_DB_PASSWORD" in message
    assert "CUBE_API_SECRET" in message

    with_them = {**SECRETS, "META_DB_PASSWORD": "pw", "CUBE_API_SECRET": "c" * 32}
    assert load_settings(path, environ=with_them).stores.meta_db.host == "meta.internal"


def test_production_refuses_secrets_written_in_the_env_file(tmp_path: Path) -> None:
    path = _profile(tmp_path, LLM_API_KEY="written-down")
    message = _error(path, SECRETS)  # even when the environment overrides it
    assert "LLM_API_KEY" in message
    assert "written-down" not in message
    assert "secret manager" in message


def test_dev_may_keep_secrets_in_the_env_file() -> None:
    assert load_settings(TEST_ENV, environ={}).app.env != "prod"


def test_a_secret_set_twice_is_refused(tmp_path: Path) -> None:
    folder = _secrets_dir(tmp_path, **SECRETS)
    message = _error(
        _profile(tmp_path), {"SECRETS_DIR": str(folder), "LLM_API_KEY": "another-value"}
    )
    assert "LLM_API_KEY" in message
    assert "another-value" not in message


def test_only_secrets_belong_in_the_secrets_dir(tmp_path: Path) -> None:
    folder = _secrets_dir(tmp_path, **SECRETS, APP_ENV="prod")
    assert "APP_ENV" in _error(_profile(tmp_path), {"SECRETS_DIR": str(folder)})


def test_a_missing_secrets_dir_fails(tmp_path: Path) -> None:
    message = _error(_profile(tmp_path), {"SECRETS_DIR": str(tmp_path / "nowhere")})
    assert "SECRETS_DIR" in message
