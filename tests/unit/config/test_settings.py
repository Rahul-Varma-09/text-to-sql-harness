"""Settings load from an env file, fail fast on missing or invalid keys, and never leak secrets."""

from collections.abc import Callable
from pathlib import Path

import pytest

from harness.config import Settings, SettingsError, get_settings, load_settings, read_env_file

REPO_ROOT = Path(__file__).resolve().parents[3]
TEST_ENV = REPO_ROOT / ".env.test"
SIGNING_KEY = "k" * 40

EnvWriter = Callable[..., Path]


@pytest.fixture
def write_env(tmp_path: Path) -> EnvWriter:
    """Write .env.test with some keys changed (str) or removed (None) to a temp file."""

    def write(**changes: str | None) -> Path:
        values = read_env_file(TEST_ENV)
        for key, value in changes.items():
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        path = tmp_path / ".env"
        path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
        return path

    return write


def _error(path: Path, environ: dict[str, str] | None = None) -> str:
    with pytest.raises(SettingsError) as info:
        load_settings(path, environ={} if environ is None else environ)
    return str(info.value)


# ------------------------------------------------------------------ loading


def test_test_env_loads_with_typed_values() -> None:
    settings = load_settings(TEST_ENV, environ={})
    assert settings.api.port == 8080
    assert settings.api.cors_origins == ("http://localhost:5173",)
    assert settings.llm.mode == "replay"
    assert not settings.stores.meta_db.configured  # blank means "not configured"
    assert settings.ui.features[0] == "chat"
    assert set(settings.sources) == {"dw_ch"}
    assert settings.sources["dw_ch"].adapter == "memory"


def test_example_loads_once_required_secret_is_supplied() -> None:
    """.env.example holds safe defaults: only the REQUIRED blanks need filling."""
    settings = load_settings(
        REPO_ROOT / ".env.example",
        environ={
            "AUTH_PSEUDONYM_KEY": SIGNING_KEY,
            "GOV_TOKEN_SIGNING_KEY": SIGNING_KEY,
            "AUTH_LOGIN_URL": "https://auth.example.test/login",
            "AUTH_VALIDATE_URL": "https://auth.example.test/validate",
            "AUTH_LOGOUT_URL": "https://auth.example.test/logout",
        },
    )
    assert settings.app.env == "dev"


def test_example_without_signing_key_fails() -> None:
    assert "AUTH_PSEUDONYM_KEY: is empty; it must be set" in _error(REPO_ROOT / ".env.example")


def test_settings_are_immutable() -> None:
    settings = load_settings(TEST_ENV, environ={})
    with pytest.raises(ValueError, match="frozen"):
        settings.api.port = 1


def test_process_environment_overrides_file() -> None:
    settings = load_settings(TEST_ENV, environ={"API_PORT": "9090", "UNRELATED_VAR": "x"})
    assert settings.api.port == 9090


def test_env_file_selected_by_env_file_key(write_env: EnvWriter) -> None:
    path = write_env(API_PORT="7070")
    assert load_settings(environ={"ENV_FILE": str(path)}).api.port == 7070


def test_explicit_env_file_must_exist(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="does not exist"):
        load_settings(environ={"ENV_FILE": str(tmp_path / "missing.env")})


def test_without_a_file_the_environment_alone_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production: no .env file, the same keys injected as environment variables."""
    monkeypatch.chdir(tmp_path)  # no default .env here
    settings = load_settings(environ=read_env_file(TEST_ENV))
    assert settings.app.name == "t2s-harness-test"


def test_no_file_and_no_environment_says_what_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SettingsError, match=r"no settings found.*Copy \.env\.example to \.env"):
        load_settings(environ={"PATH": "/usr/bin"})


def test_get_settings_is_cached_and_reads_env_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV_FILE", str(TEST_ENV))
    get_settings.cache_clear()
    try:
        first = get_settings()
        assert isinstance(first, Settings)
        assert get_settings() is first
    finally:
        get_settings.cache_clear()


# ------------------------------------------------------------------ fail fast


@pytest.mark.parametrize("key", ["API_PORT", "ROUTE_ASK", "LOG_LEVEL", "SOURCE_IDS"])
def test_missing_key_fails_and_names_it(write_env: EnvWriter, key: str) -> None:
    message = _error(write_env(**{key: None}))
    assert key in message
    assert "required" in message.lower()


def test_missing_source_field_names_the_full_key(write_env: EnvWriter) -> None:
    assert "SOURCE__DW_CH__ROLE" in _error(write_env(SOURCE__DW_CH__ROLE=None))


def test_unknown_key_in_file_fails(write_env: EnvWriter) -> None:
    assert "API_POTR" in _error(write_env(API_POTR="8080"))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("API_PORT", "not-a-port"),
        ("API_PORT", "70000"),
        ("API_BASE_PATH", "api"),
        ("API_VERSION", "1"),
        ("APP_ENV", "production"),
        ("ROUTE_ASK", "/Ask Me"),
        ("APP_NAME", ""),
        ("TRACE_SAMPLE_RATE", "1.5"),
        ("UI_FEATURES", "chat,unknown"),
        ("UI_CURRENCY", "inr"),
        ("AUTH_PSEUDONYM_KEY", "short"),
        ("VECTOR_HYBRID", "maybe"),
    ],
)
def test_invalid_value_fails_and_names_key(write_env: EnvWriter, key: str, value: str) -> None:
    assert key in _error(write_env(**{key: value}))


def test_memory_adapter_refuses_connection_properties(write_env: EnvWriter) -> None:
    assert "META_DB_ADAPTER=memory would ignore them" in _error(write_env(META_DB_HOST="db"))


def test_other_adapters_need_host_and_database(write_env: EnvWriter) -> None:
    assert "META_DB_ADAPTER=postgres needs META_DB_HOST and META_DB_DATABASE" in _error(
        write_env(META_DB_ADAPTER="postgres")
    )
    assert "needs META_DB_DATABASE" in _error(
        write_env(META_DB_ADAPTER="postgres", META_DB_HOST="db")
    )


def test_metadata_database_properties(write_env: EnvWriter) -> None:
    path = write_env(
        META_DB_ADAPTER="postgres",
        META_DB_HOST="db.internal",
        META_DB_PORT="55432",
        META_DB_USER="t2s",
        META_DB_PASSWORD="pw",
        META_DB_DATABASE="t2s_meta",
        META_DB_SECURE="true",
    )
    meta = load_settings(path, environ={}).stores.meta_db
    assert (meta.host, meta.port, meta.user, meta.database, meta.secure) == (
        "db.internal",
        55432,
        "t2s",
        "t2s_meta",
        True,
    )
    assert meta.password is not None
    assert meta.password.get_secret_value() == "pw"
    assert "event log database needs MEMORY_DB_DATABASE" in _error(write_env(MEMORY_DB_HOST="db"))


def test_duplicate_ui_routes_fail(write_env: EnvWriter) -> None:
    assert "duplicated: /chat" in _error(write_env(UI_ROUTE_REVIEW="/chat"))


def test_duplicate_routes_fail(write_env: EnvWriter) -> None:
    assert "duplicated: /ask" in _error(write_env(ROUTE_SESSIONS="/ask"))


def test_refresh_must_outlive_access(write_env: EnvWriter) -> None:
    assert "AUTH_REFRESH_TTL_S" in _error(write_env(AUTH_REFRESH_TTL_S="60"))


def test_every_problem_is_reported_at_once(write_env: EnvWriter) -> None:
    message = _error(write_env(API_PORT=None, UI_PAGE_SIZE="0"))
    assert "API_PORT" in message
    assert "UI_PAGE_SIZE" in message


# ------------------------------------------------------------------ cross-field rules


@pytest.mark.parametrize("mode", ["live", "record"])
def test_live_llm_needs_key_and_models(write_env: EnvWriter, mode: str) -> None:
    message = _error(write_env(LLM_MODE=mode, LLM_SMALL_MODEL="", LLM_FRONTIER_MODEL=""))
    assert f"LLM_MODE={mode} needs" in message
    for key in ("LLM_API_KEY", "LLM_SMALL_MODEL", "LLM_FRONTIER_MODEL"):
        assert key in message


def test_live_llm_loads_when_configured(write_env: EnvWriter) -> None:
    path = write_env(
        LLM_MODE="live", LLM_API_KEY="k", LLM_SMALL_MODEL="small", LLM_FRONTIER_MODEL="big"
    )
    assert load_settings(path, environ={}).llm.small_model == "small"


def test_prod_requires_live_llm(write_env: EnvWriter) -> None:
    assert "APP_ENV=prod requires LLM_MODE=live" in _error(write_env(APP_ENV="prod"))


def test_source_block_for_undeclared_id_fails(write_env: EnvWriter) -> None:
    message = _error(write_env(SOURCE__OPS_PG__ADAPTER="postgres"))
    assert "SOURCE__OPS_PG__ADAPTER" in message
    assert "not listed in SOURCE_IDS" in message


def test_declared_source_without_block_fails(write_env: EnvWriter) -> None:
    assert "SOURCE__OPS_PG__ADAPTER" in _error(write_env(SOURCE_IDS="dw_ch,ops_pg"))


def test_analytics_route_must_name_another_source(write_env: EnvWriter) -> None:
    message = _error(write_env(SOURCE__DW_CH__ANALYTICS_ROUTE="nowhere"))
    assert "SOURCE__DW_CH__ANALYTICS_ROUTE" in message


def test_two_sources_with_a_route(write_env: EnvWriter) -> None:
    path = write_env(
        SOURCE_IDS="dw_ch,events_cass",
        SOURCE__EVENTS_CASS__ADAPTER="memory",
        SOURCE__EVENTS_CASS__HOST="",
        SOURCE__EVENTS_CASS__PORT="",
        SOURCE__EVENTS_CASS__USER="",
        SOURCE__EVENTS_CASS__PASSWORD="",
        SOURCE__EVENTS_CASS__DATABASE="",
        SOURCE__EVENTS_CASS__SECURE="false",
        SOURCE__EVENTS_CASS__ROLE="",
        SOURCE__EVENTS_CASS__QUERY_ROLES="",
        SOURCE__EVENTS_CASS__ANALYTICS_ROUTE="dw_ch",
    )
    sources = load_settings(path, environ={}).sources
    assert sources["events_cass"].analytics_route == "dw_ch"


# ------------------------------------------------------------------ secrets


def test_secrets_never_appear_in_repr_or_dump(write_env: EnvWriter) -> None:
    secret = "s3cr3t-value-that-must-not-leak-0000000"
    dsn_secret = "dsn-password-must-not-leak"
    source_secret = "source-password-must-not-leak"
    path = write_env(
        AUTH_PSEUDONYM_KEY=secret,
        META_DB_ADAPTER="postgres",
        META_DB_HOST="h",
        META_DB_DATABASE="db",
        META_DB_PASSWORD=dsn_secret,
        SOURCE__DW_CH__ADAPTER="clickhouse",
        SOURCE__DW_CH__PASSWORD=source_secret,
    )
    settings = load_settings(path, environ={})
    rendered = repr(settings) + str(settings.model_dump())
    assert secret not in rendered
    assert dsn_secret not in rendered
    assert source_secret not in rendered
    assert settings.auth.pseudonym_key.get_secret_value() == secret


def test_errors_never_echo_values(write_env: EnvWriter) -> None:
    secret = "tiny-secret"
    assert secret not in _error(write_env(AUTH_PSEUDONYM_KEY=secret))


def test_the_ingest_schedule_needs_five_cron_fields(write_env: Callable[..., Path]) -> None:
    message = _error(write_env(INGEST_SCHEDULE_CRON="0 2 * *"))
    assert "INGEST_SCHEDULE_CRON" in message
    assert "needs 5 cron fields" in message
    assert (
        load_settings(write_env(INGEST_SCHEDULE_CRON=""), environ={}).ingest.schedule_cron is None
    )


def test_source_connection_properties(write_env: EnvWriter) -> None:
    path = write_env(
        SOURCE__DW_CH__ADAPTER="clickhouse",
        SOURCE__DW_CH__HOST="ch.internal",
        SOURCE__DW_CH__PORT="58123",
        SOURCE__DW_CH__USER="harness_ro",
        SOURCE__DW_CH__PASSWORD="pw",
        SOURCE__DW_CH__DATABASE="silver,bronze",
        SOURCE__DW_CH__SECURE="true",
    )
    source = load_settings(path, environ={}).sources["dw_ch"]
    assert (source.host, source.port, source.user, source.database, source.secure) == (
        "ch.internal",
        58123,
        "harness_ro",
        ("silver", "bronze"),
        True,
    )
    assert "SOURCE__DW_CH__PORT" in _error(
        write_env(SOURCE__DW_CH__ADAPTER="clickhouse", SOURCE__DW_CH__PORT="99999")
    )
    # the memory adapter has nothing to connect to
    assert "takes no connection properties (HOST set)" in _error(write_env(SOURCE__DW_CH__HOST="h"))


# ------------------------------------------------------------------ on-prem LLM


def test_an_on_prem_llm_needs_its_server_not_the_anthropic_key() -> None:
    local = {
        "LLM_MODE": "live",
        "LLM_SMALL_ADAPTER": "openai_compat",
        "LLM_FRONTIER_ADAPTER": "openai_compat",
        "LLM_SMALL_MODEL": "qwen2.5-7b-instruct",
        "LLM_FRONTIER_MODEL": "qwen2.5-32b-instruct",
    }
    message = _error(REPO_ROOT / ".env.test", environ=local)
    assert "LLM_SMALL_BASE_URL" in message
    assert "LLM_FRONTIER_BASE_URL" in message
    assert "LLM_API_KEY" not in message
    urls = {
        "LLM_SMALL_BASE_URL": "http://llm.test:8081/v1",
        "LLM_FRONTIER_BASE_URL": "http://llm.test:8081/v1",
    }
    settings = load_settings(REPO_ROOT / ".env.test", environ=local | urls)
    assert settings.llm.small_adapter == "openai_compat"
    assert settings.llm.local_api_key is None


def test_an_unknown_llm_adapter_is_refused() -> None:
    assert "LLM_SMALL_ADAPTER" in _error(
        REPO_ROOT / ".env.test", environ={"LLM_SMALL_ADAPTER": "openai"}
    )
