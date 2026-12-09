"""The integration stack (native Postgres and ClickHouse, the rest in compose), its env file and
.env.integration agree with each other."""

from pathlib import Path
from urllib.parse import urlsplit

from harness.config import load_settings
from testkit.seed import load_infra_env

REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE = (REPO_ROOT / "tests" / "infra" / "compose.yaml").read_text(encoding="utf-8")
INFRA = load_infra_env()
SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})


def _port(url: str) -> int | None:
    return urlsplit(url).port


def test_compose_publishes_every_port_on_loopback_only() -> None:
    for var in (
        "T2S_QDRANT_PORT",
        "T2S_REDIS_PORT",
        "T2S_CUBE_PORT",
    ):
        assert f'"127.0.0.1:${{{var}}}:' in COMPOSE


def test_stores_point_at_compose_ports() -> None:
    stores, celery = SETTINGS.stores, SETTINGS.celery
    for db in (stores.meta_db, stores.memory_db):
        assert (db.host, db.port, db.user) == (INFRA.host, INFRA.pg_port, INFRA.pg_admin_user)
        assert db.password is not None
        assert db.password.get_secret_value() == INFRA.pg_admin_password
    assert (stores.meta_db.database, stores.memory_db.database) == ("t2s_meta", "t2s_memory")
    assert stores.vector_url is not None
    assert _port(stores.vector_url) == INFRA.qdrant_port
    for url in (stores.memory_cache_url, celery.broker_url, celery.result_backend):
        assert url is not None
        assert _port(url.get_secret_value()) == INFRA.redis_port


def test_sources_use_the_read_only_role() -> None:
    expected = {
        "clickhouse": (INFRA.ch_http_port, ("silver", "bronze")),  # the seed's, modelled first
        "postgres": (INFRA.pg_port, (INFRA.pg_warehouse_db,)),  # its modelled tables (P5.3)
    }
    assert {sid: s.adapter for sid, s in SETTINGS.sources.items()} == {
        "dw_ch": "clickhouse",
        "dw_pg": "postgres",
    }
    for source in SETTINGS.sources.values():
        assert (source.port, source.database) == expected[source.adapter]
        assert source.host == INFRA.host
        assert source.user == INFRA.ro_user == source.role
        assert source.password is not None
        assert source.password.get_secret_value() == INFRA.ro_password
        assert source.query_roles == (INFRA.ro_user, INFRA.pune_user)


def test_cube_reaches_every_source() -> None:
    for source_id, source in SETTINGS.sources.items():
        prefix = f"SOURCE__{source_id.upper()}__"
        assert f"{prefix}ADAPTER: {source.adapter}" in COMPOSE
        # the databases run natively: Cube, in a container, reaches them on the host
        assert f"{prefix}HOST: host.docker.internal" in COMPOSE


def test_postgres_and_clickhouse_are_native_not_compose_services() -> None:
    assert "image: postgres" not in COMPOSE
    assert "image: clickhouse" not in COMPOSE
    assert "SOURCE__DW_CH__PORT: ${T2S_CH_HTTP_PORT}" in COMPOSE
    assert "SOURCE__DW_PG__PORT: ${T2S_PG_PORT}" in COMPOSE
    native = REPO_ROOT / "tests" / "infra" / "native"
    assert {p.name for p in native.iterdir()} >= {
        "postgres_setup.sh",
        "clickhouse_setup.sh",
        "clickhouse_system_logs.xml",
    }


def test_native_clickhouse_runs_in_utc() -> None:
    """A local zone (Homebrew's default) shifts every date-filtered answer at day boundaries:
    the golden set's oracle dropped to 96/110 on Asia/Kolkata."""
    script = (REPO_ROOT / "tests" / "infra" / "native" / "clickhouse_setup.sh").read_text()
    assert "<timezone>UTC</timezone>" in script


def test_integration_env_keeps_tests_offline_for_llms() -> None:
    assert SETTINGS.llm.mode == "replay"
    assert SETTINGS.observability.otel_exporter_otlp_endpoint is None


def test_cube_settings_match_the_compose_service() -> None:
    cube = SETTINGS.cube
    assert cube.api_url is not None
    assert _port(cube.api_url) == INFRA.cube_port
    assert cube.api_secret is not None
    assert cube.api_secret.get_secret_value() == INFRA.cube_api_secret
    assert cube.model_dir == INFRA.cube_model_dir  # the directory the Cube container mounts
    assert "../../${T2S_CUBE_MODEL_DIR}:/cube/conf/model" in COMPOSE
