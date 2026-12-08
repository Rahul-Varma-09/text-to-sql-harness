"""Connection details for the integration stack, read from tests/infra/compose.env (the same
file docker compose uses), so the loader and the containers cannot disagree."""

from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

COMPOSE_ENV = Path(__file__).resolve().parents[2] / "tests" / "infra" / "compose.env"
LOCALHOST = "127.0.0.1"  # hardcode-ok: compose publishes every port on loopback only


@dataclass(frozen=True)
class InfraEnv:
    host: str
    pg_port: int
    pg_admin_user: str
    pg_admin_password: str
    pg_warehouse_db: str
    """The Postgres database the seed is mirrored into, a source (P1.4, P5.3)."""
    ch_http_port: int
    ch_admin_user: str
    ch_admin_password: str
    qdrant_port: int
    redis_port: int
    ro_user: str
    ro_password: str
    pune_user: str
    """A second read-only role; a row policy limits it to Pune's vehicles (P3.7)."""
    pune_password: str
    cube_port: int
    cube_api_secret: str
    cube_model_dir: str


def load_infra_env(path: Path = COMPOSE_ENV) -> InfraEnv:
    values = {k: v or "" for k, v in dotenv_values(path).items()}
    return InfraEnv(
        host=LOCALHOST,
        pg_port=int(values["T2S_PG_PORT"]),
        pg_admin_user=values["T2S_PG_ADMIN_USER"],
        pg_admin_password=values["T2S_PG_ADMIN_PASSWORD"],
        pg_warehouse_db=values["T2S_PG_WAREHOUSE_DB"],
        ch_http_port=int(values["T2S_CH_HTTP_PORT"]),
        ch_admin_user=values["T2S_CH_ADMIN_USER"],
        ch_admin_password=values["T2S_CH_ADMIN_PASSWORD"],
        qdrant_port=int(values["T2S_QDRANT_PORT"]),
        redis_port=int(values["T2S_REDIS_PORT"]),
        ro_user=values["T2S_RO_USER"],
        ro_password=values["T2S_RO_PASSWORD"],
        pune_user=values["T2S_PUNE_USER"],
        pune_password=values["T2S_PUNE_PASSWORD"],
        cube_port=int(values["T2S_CUBE_PORT"]),
        cube_api_secret=values["T2S_CUBE_API_SECRET"],
        cube_model_dir=values["T2S_CUBE_MODEL_DIR"],
    )
