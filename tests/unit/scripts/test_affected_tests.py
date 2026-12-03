"""scripts/affected_tests.py selects tests through the import graph."""

import subprocess
from pathlib import Path

import pytest

import affected_tests

TREE = {
    "harness/__init__.py": "",
    "harness/core/__init__.py": "from harness.core.models import Thing\n",
    "harness/core/models.py": "class Thing: ...\n",
    "harness/query/__init__.py": "from .planner import plan\n",
    "harness/query/planner.py": "from harness.core import Thing\n\ndef plan() -> None: ...\n",
    "harness/insights/__init__.py": "",
    "harness/insights/rules.py": "X = 1\n",
    "adapters/llm/adapter_llm/__init__.py": "from adapter_llm.client import C\n",
    "adapters/llm/adapter_llm/client.py": "import harness.query\n\nclass C: ...\n",
    "scripts/check_x.py": "Y = 2\n",
    "tests/unit/core/test_models.py": "from harness.core import Thing\n",
    "tests/unit/query/test_planner.py": "from harness.query import plan\n",
    "tests/unit/insights/test_rules.py": "from harness.insights.rules import X\n",
    "tests/unit/adapters/test_client.py": "from adapter_llm import C\n",
    "tests/unit/scripts/test_check_x.py": "import check_x\n",
    "tests/unit/test_scaffold.py": "",
}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for rel, source in TREE.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return tmp_path


def _select(root: Path, *changed: str) -> list[str]:
    return affected_tests.affected(root, changed)


def test_leaf_change_selects_its_importers(root: Path) -> None:
    assert _select(root, "harness/insights/rules.py") == [
        "tests/unit/insights/test_rules.py",
        "tests/unit/test_scaffold.py",
    ]


def test_change_propagates_through_reexports_and_packages(root: Path) -> None:
    assert _select(root, "harness/core/models.py") == [
        "tests/unit/adapters/test_client.py",
        "tests/unit/core/test_models.py",
        "tests/unit/query/test_planner.py",
        "tests/unit/test_scaffold.py",
    ]


def test_relative_imports_are_followed(root: Path) -> None:
    selected = _select(root, "harness/query/planner.py")
    assert "tests/unit/query/test_planner.py" in selected
    assert "tests/unit/adapters/test_client.py" in selected
    assert "tests/unit/core/test_models.py" not in selected


def test_scripts_resolve_by_bare_name(root: Path) -> None:
    assert "tests/unit/scripts/test_check_x.py" in _select(root, "scripts/check_x.py")


def test_a_changed_test_selects_itself(root: Path) -> None:
    assert "tests/unit/core/test_models.py" in _select(root, "tests/unit/core/test_models.py")


@pytest.mark.parametrize(
    "path",
    ["pyproject.toml", "uv.lock", ".env.test", "config/llm_prices.toml", "tests/conftest.py",
     ".github/workflows/ci.yml", "tests/infra/compose.yaml", "data/unknown.csv",
     "harness/core/deleted.py"],
)  # fmt: skip
def test_global_or_unknown_changes_select_everything(root: Path, path: str) -> None:
    assert _select(root, path) == [affected_tests.ALL]


@pytest.mark.parametrize("path", ["README.md", "web/src/App.tsx", ".gitignore"])
def test_docs_and_web_select_nothing(root: Path, path: str) -> None:
    assert _select(root, path) == []


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)  # noqa: S603, S607


def test_changed_files_reads_the_working_tree(root: Path) -> None:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
    (root / "harness/insights/rules.py").write_text("X = 2\n", encoding="utf-8")
    (root / "harness/insights/new.py").write_text("", encoding="utf-8")
    assert affected_tests.changed_files(root, None) == [
        "harness/insights/new.py",
        "harness/insights/rules.py",
    ]


def test_without_git_history_everything_runs(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert affected_tests.changed_files(root, None) is None
    assert affected_tests.main(["--root", str(root)]) == 0
    assert capsys.readouterr().out == "tests\n"
