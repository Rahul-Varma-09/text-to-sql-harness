"""scripts/check_boundaries.py enforces ground rule 1."""

from pathlib import Path

import pytest

import check_boundaries

REPO_ROOT = Path(__file__).resolve().parents[3]


def _write(root: Path, rel: str, source: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for module in ("query", "semantic"):
        _write(tmp_path, f"harness/{module}/__init__.py")
        _write(tmp_path, f"harness/{module}/internal.py")
    _write(tmp_path, "harness/semantic/sub/__init__.py")
    _write(tmp_path, "app/__init__.py")
    return tmp_path


def _reasons(root: Path) -> list[str]:
    return [v.imported for v in check_boundaries.check(root)]


@pytest.mark.parametrize(
    "source",
    [
        "import harness.semantic",
        "from harness.semantic import Metric",
        "from harness import semantic",
        "from harness.query.internal import helper",  # own module: unrestricted
        "from .internal import helper",
        "import json",
    ],
)
def test_allowed_imports(tree: Path, source: str) -> None:
    _write(tree, "harness/query/planner.py", source)
    assert _reasons(tree) == []


@pytest.mark.parametrize(
    ("source", "imported"),
    [
        ("import harness.semantic.internal", "harness.semantic.internal"),
        ("from harness.semantic.internal import x", "harness.semantic.internal"),
        ("from harness.semantic import internal", "harness.semantic.internal"),
        ("from harness.semantic import sub", "harness.semantic.sub"),
        ("import app", "app"),
        ("from app.routers import ask", "app.routers"),
    ],
)
def test_refused_imports_from_a_module(tree: Path, source: str, imported: str) -> None:
    _write(tree, "harness/query/planner.py", source)
    assert _reasons(tree) == [imported]


def test_exported_name_matching_a_submodule_case_insensitively_is_allowed(tree: Path) -> None:
    """``Internal`` (a class) is not ``internal.py``, even on case-insensitive filesystems."""
    _write(tree, "harness/query/planner.py", "from harness.semantic import Internal")
    assert _reasons(tree) == []


def test_app_and_adapters_must_use_interfaces(tree: Path) -> None:
    _write(tree, "app/main.py", "from harness.query.internal import x\nimport harness.query")
    _write(tree, "adapters/llm/llm_adapter/client.py", "import harness.semantic.internal")
    assert sorted(_reasons(tree)) == ["harness.query.internal", "harness.semantic.internal"]


def test_tests_are_exempt(tree: Path) -> None:
    _write(tree, "tests/unit/test_x.py", "from harness.query.internal import helper")
    assert _reasons(tree) == []


def test_main_exit_codes(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_boundaries.main([str(tree)]) == 0
    _write(tree, "harness/query/planner.py", "import harness.semantic.internal")
    assert check_boundaries.main([str(tree)]) == 1
    assert "harness/query/planner.py:1" in capsys.readouterr().out


# Reads every file in the repository: about 0.8 s alone, so the unit tier's 1 s limit
# failed it now and then under a full run's load.
@pytest.mark.timeout(5)
def test_repository_respects_boundaries() -> None:
    assert check_boundaries.check(REPO_ROOT) == []
