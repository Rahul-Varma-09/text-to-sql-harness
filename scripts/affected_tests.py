"""Select the test files affected by a change, through the import graph.

A changed Python module affects every module that imports it, directly or transitively;
the affected test files are the ``tests/**/test_*.py`` files in that set. Changes that can
affect anything (dependencies, settings, env files, test plugins, CI) select everything;
documentation and the web app (tested separately) select nothing.

Prints ``tests`` (run everything), nothing (run nothing), or one test path per line.

Usage: python scripts/affected_tests.py [--base REF] [--files PATH ...]
  --base   compare the working tree with REF (default: merge-base with origin/main, else HEAD)
  --files  use these changed paths instead of asking git
"""

import argparse
import ast
import fnmatch
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

ALL = "tests"

RUN_EVERYTHING = (
    "pyproject.toml",
    "uv.lock",
    "Makefile",
    ".python-version",
    ".env.*",
    ".pre-commit-config.yaml",
    "config/*",
    "adapters/*/pyproject.toml",
    "tests/conftest.py",
    "tests/infra/*",
    "testkit/pytest_tiers.py",
    ".github/*",
)
RUN_NOTHING = ("*.md", "web/*", ".editorconfig", ".gitignore", "LICENSE")
REPO_WIDE_TESTS = (
    "tests/unit/test_scaffold.py",
    "tests/unit/scripts/test_check_boundaries.py",
    "tests/unit/scripts/test_check_hardcoded.py",
)
"""Tests that scan the whole repository, so any Python change can affect them."""


def module_name(rel: Path) -> list[str]:
    """Importable names for a repo-relative .py path (scripts/ is also on the test path)."""
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return []
    names = []
    if parts[0] == "adapters" and len(parts) >= 3:
        names.append(".".join(parts[2:]))
    elif parts[0] == "scripts":
        names.append(".".join(parts[1:]))
    names.append(".".join(parts))
    return names


def _python_files(root: Path) -> Iterable[Path]:
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if any(
            part.startswith(".") or part in {"__pycache__", "node_modules"} for part in rel.parts
        ):
            continue
        yield rel


def _imports(root: Path, rel: Path, own: str) -> set[str]:
    tree = ast.parse((root / rel).read_text(encoding="utf-8"), filename=str(rel))
    is_package = rel.name == "__init__.py"
    package = own if is_package else own.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
                prefix = ".".join(base)
                module = f"{prefix}.{node.module}" if node.module else prefix
            else:
                module = node.module or ""
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


def build_graph(root: Path) -> tuple[set[str], dict[str, set[str]]]:
    """(every Python file, file -> files that import it), as repo-relative paths."""
    files: dict[str, Path] = {}
    for rel in _python_files(root):
        for name in module_name(rel):
            files[name] = rel
    importers: dict[str, set[str]] = defaultdict(set)
    for name, rel in list(files.items()):
        if module_name(rel)[-1] != name:  # parse each file once, under its full path name
            continue
        for imported in _imports(root, rel, name):
            # importing a.b.c also runs a/__init__ and a/b/__init__
            pieces = imported.split(".")
            for i in range(1, len(pieces) + 1):
                target = ".".join(pieces[:i])
                if target in files:
                    importers[str(files[target])].add(str(rel))
    return {str(rel) for rel in files.values()}, importers


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def affected(root: Path, changed: Iterable[str]) -> list[str]:
    changed = [c for c in changed if c]
    if any(_matches(path, RUN_EVERYTHING) for path in changed):
        return [ALL]
    files, importers = build_graph(root)
    frontier = [c for c in changed if c.endswith(".py") and c in files]
    unknown_python = [c for c in changed if c.endswith(".py") and c not in files]
    if unknown_python:  # deleted or moved modules: importers can't be traced any more
        return [ALL]
    seen = set(frontier)
    while frontier:
        current = frontier.pop()
        for importer in importers.get(current, ()):
            if importer not in seen:
                seen.add(importer)
                frontier.append(importer)
    leftovers = [c for c in changed if not c.endswith(".py") and not _matches(c, RUN_NOTHING)]
    if leftovers:  # a data file we have no rule for: be safe
        return [ALL]
    if any(c.endswith(".py") for c in changed):
        seen.update(path for path in REPO_WIDE_TESTS if (root / path).is_file())
    return sorted(
        path for path in seen if path.startswith("tests/") and Path(path).name.startswith("test_")
    )


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed git arguments
        ["git", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def changed_files(root: Path, base: str | None) -> list[str] | None:
    """Working-tree changes against ``base`` plus untracked files; None if git can't say."""
    try:
        if base is None:
            try:
                base = _git(root, "merge-base", "HEAD", "origin/main").strip()
            except subprocess.CalledProcessError:
                base = "HEAD"
        diff = _git(root, "diff", "--name-only", base)
        untracked = _git(root, "ls-files", "--others", "--exclude-standard")
    except subprocess.CalledProcessError, FileNotFoundError:
        return None
    return sorted({*diff.splitlines(), *untracked.splitlines()})


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default=None)
    parser.add_argument("--files", nargs="*", default=None)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    changed = args.files if args.files is not None else changed_files(args.root, args.base)
    selection = [ALL] if changed is None else affected(args.root, changed)
    for line in selection:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
