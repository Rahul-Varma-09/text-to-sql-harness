"""scripts/check_hardcoded.py enforces ground rule 2."""

from pathlib import Path

import pytest

import check_hardcoded

REPO_ROOT = Path(__file__).resolve().parents[3]
REL = Path("harness/query/x.py")


def _kinds(source: str) -> list[str]:
    return [f.kind for f in check_hardcoded.check_source(source, REL)]


@pytest.mark.parametrize(
    ("source", "kind"),
    [
        ('URL = "http://localhost:8080/api"', "URL or DSN"),
        ('DSN = "postgresql://u:p@db:5432/meta"', "URL or DSN"),
        ('DSN = "clickhouse://default@ch:9000"', "URL or DSN"),
        ('DSN = "host=db port=5432 dbname=meta user=x"', "libpq DSN"),
        ('HOST = "localhost"', "host"),
        ('HOST = "10.0.0.12"', "host"),
        ('HOST = "api.anthropic.com"', "host"),
        ('ADDR = "redis:6379"', "host:port"),
        ('PATH = "/api/v1/ask"', "API path"),
        ('router = APIRouter(prefix="/ask")', "API path"),
        ('MODEL = "claude-haiku-4-5"', "model ID"),
        ('MODEL = "gpt-4o"', "model ID"),
        ("API_PORT = 8080", "port"),
        ("port: int = 5432", "port"),
        ("serve(app, port=8000)", "port"),
        ("self.db_port = 5432", "port"),
        ('url = f"{base}/ask"', "API path"),
    ],
)
def test_flags_configuration_literals(source: str, kind: str) -> None:
    assert _kinds(source) == [kind]


@pytest.mark.parametrize(
    "source",
    [
        '"""Module docstring mentioning http://example.com and /api/v1/ask."""',
        'def f() -> None:\n    """See http://localhost:8080."""',
        'NAME = "harness.query"',
        'import_module("harness.config")',
        'SEP = "/"',
        'MSG = "Read settings, never os.environ."',
        'url = f"{base}/{version}"',
        "TIMEOUT = 8080",
        "port_count = True",
        "MAX_ROWS = 10000",
        'PATTERN = r"^[a-z]+://"',
        'URL = "http://localhost:8080"  # hardcode-ok: documented local default',
        '@router.get("/login")\nasync def login() -> None: ...',
        '@router.patch("/users/{user_id}")\nasync def update() -> None: ...',
        '@router.api_route(path="/me")\nasync def me() -> None: ...',
    ],
)
def test_ignores_non_configuration(source: str) -> None:
    assert _kinds(source) == []


@pytest.mark.parametrize(
    ("source", "kind"),
    [
        ('@router.get("http://localhost:8080/login")\nasync def f() -> None: ...', "URL or DSN"),
        ('requests.get("http://api.invalid/x")', "URL or DSN"),
        ('client.get("/api/v1/health")', "API path"),
        ('router.get("/login")', "API path"),
    ],
)
def test_route_exemption_is_narrow(source: str, kind: str) -> None:
    assert kind in _kinds(source)


def test_pragma_needs_a_reason() -> None:
    assert _kinds('URL = "http://x.io"  # hardcode-ok:') == ["URL or DSN"]


def test_settings_module_and_tests_are_exempt(tmp_path: Path) -> None:
    for rel in ("harness/config/settings.py", "tests/unit/test_x.py"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True)
        path.write_text('URL = "http://localhost:8080"\n', encoding="utf-8")
    assert check_hardcoded.check(tmp_path) == []


def test_main_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "app" / "main.py"
    path.parent.mkdir()
    path.write_text("X = 1\n", encoding="utf-8")
    assert check_hardcoded.main([str(tmp_path)]) == 0
    path.write_text('X = "http://localhost:8080"\n', encoding="utf-8")
    assert check_hardcoded.main([str(tmp_path)]) == 1
    assert "app/main.py:1: URL or DSN" in capsys.readouterr().out


# Reads every file in the repository: about 0.8 s alone, so the unit tier's 1 s limit
# failed it now and then under a full run's load.
@pytest.mark.timeout(5)
def test_repository_has_no_hardcoded_config() -> None:
    assert check_hardcoded.check(REPO_ROOT) == []
