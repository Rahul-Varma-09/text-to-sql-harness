"""The container images' own checks: the backend image's build check (every module imports, every
adapter loads, every shipped skill and file parses) and its health check (the liveness route of
the container's own settings)."""

from collections.abc import Callable
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

import app.image_check
from app.healthcheck import check, health_url
from app.image_check import BUILDS_THE_APP, adapters, main, modules, skills
from harness.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_every_module_but_the_app_builders_imports() -> None:
    names = modules()
    assert "app.factory" in names
    assert "harness.query.retrieval" in names
    assert not BUILDS_THE_APP & set(names)


def point(group: str, name: str, value: str) -> EntryPoint:
    return EntryPoint(name=name, value=value, group=group)


def test_every_t2s_adapter_is_loaded_and_other_entry_points_are_not() -> None:
    loaded = adapters(
        [
            point("t2s.sources", "memory", "pathlib:Path"),
            point("console_scripts", "broken", "no_such_module:main"),
        ]
    )
    assert loaded == ["t2s.sources:memory"]


def test_an_adapter_that_does_not_load_fails_the_build() -> None:
    with pytest.raises(ModuleNotFoundError):
        adapters([point("t2s.auth", "gone", "no_such_adapter_module:factory")])


def test_no_adapters_installed_fails_the_build() -> None:
    with pytest.raises(RuntimeError, match="entry points"):
        adapters([])


def test_every_shipped_skill_parses() -> None:
    refs = skills(REPO_ROOT / "skills")
    assert len(refs) == len(list((REPO_ROOT / "skills").glob("*/SKILL.md")))
    assert all("@" in ref for ref in refs)


def test_a_folder_without_skills_fails_the_build(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match=r"SKILL\.md"):
        skills(tmp_path)


def shipped(series: Path) -> list[str]:
    return [
        *("--skills", str(REPO_ROOT / "skills")),
        *("--prices", str(REPO_ROOT / "config/llm_prices.toml")),
        *("--rules", str(REPO_ROOT / "insights/rules")),
        *("--monitors", str(REPO_ROOT / "insights/monitors.yaml")),
        *("--series", str(series)),
    ]


def test_the_shipped_files_pass_the_build_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.image_check, "adapters", lambda: ["t2s.sources:memory"])
    assert main(shipped(REPO_ROOT / "forecast/series.yaml")) == 0


def test_a_broken_shipped_file_fails_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app.image_check, "adapters", lambda: ["t2s.sources:memory"])
    bad = tmp_path / "series.yaml"
    bad.write_text("series: [", encoding="utf-8")
    with pytest.raises(Exception, match="series"):
        main(shipped(bad))


def test_the_health_check_asks_the_settings_liveness_route_on_loopback(settings: Settings) -> None:
    api = settings.api
    assert health_url(settings) == (
        f"http://127.0.0.1:{api.port}{api.base_path}/{api.version}{settings.routes.health}"
    )


def test_the_health_check_passes_only_on_200(settings: Settings) -> None:
    asked: list[str] = []

    def answer(status: int) -> Callable[[str], int]:
        def fetch(url: str) -> int:
            asked.append(url)
            return status

        return fetch

    assert check(settings, answer(200))
    assert not check(settings, answer(503))
    assert asked == [health_url(settings)] * 2


def test_an_api_that_is_down_fails_the_health_check(settings: Settings) -> None:
    def refused(url: str) -> int:
        raise ConnectionRefusedError(url)

    assert not check(settings, refused)
