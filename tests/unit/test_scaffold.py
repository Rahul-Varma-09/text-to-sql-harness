"""The repository layout that the ground rules depend on."""

import importlib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = REPO_ROOT / "harness"

# Ground rule 1: each of these exposes a package with a public interface and its own tests.
RULE_ONE_MODULES = {
    "knowledge",
    "semantic",
    "query",
    "memory",
    "insights",
    "forecast",
    "governance",
    "orchestration",
    "skills",
    "evals",
}


def _module_names() -> list[str]:
    return sorted(p.parent.name for p in HARNESS.glob("*/__init__.py"))


def test_rule_one_modules_exist() -> None:
    assert set(_module_names()) >= RULE_ONE_MODULES


@pytest.mark.parametrize("name", _module_names())
def test_module_has_readme_and_docstring(name: str) -> None:
    assert (HARNESS / name / "README.md").is_file(), f"harness/{name} needs a README.md"
    module = importlib.import_module(f"harness.{name}")
    assert module.__doc__, f"harness.{name} needs a one-line docstring saying what it owns"


@pytest.mark.parametrize("top", ["harness", "app", "adapters", "web", "skills", "tests"])
def test_top_level_directories_exist(top: str) -> None:
    assert (REPO_ROOT / top).is_dir()
