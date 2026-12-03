"""T0 check for ground rule 1: modules talk only through their public interfaces.

For every Python file under harness/, app/, adapters/ and scripts/ (tests are exempt):

1. A cross-module import names only the module package, ``harness.<module>``.
   ``harness.<other>.<anything>`` reaches into internals and is refused, and so is
   ``from harness.<other> import <submodule>``.
2. Code inside ``harness`` never imports the application layer (``app``).

Imports inside a module's own package are unrestricted. Parent-relative imports are
banned by ruff (TID252), so every cross-module import is absolute and visible here.

Usage: python scripts/check_boundaries.py [REPO_ROOT]
"""

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

PACKAGE = "harness"
APP_PACKAGE = "app"
SCANNED_DIRS = ("harness", "app", "adapters", "testkit", "scripts")


@dataclass(frozen=True)
class Violation:
    path: Path
    line: int
    imported: str
    reason: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.imported}: {self.reason}"


def _owning_module(rel: Path) -> str | None:
    """Return <module> for files at harness/<module>/..., else None."""
    parts = rel.parts
    if len(parts) >= 3 and parts[0] == PACKAGE:  # harness/<module>/<file>
        return parts[1]
    return None


def _is_submodule(root: Path, module: str, name: str) -> bool:
    """Exact, case-sensitive match, so ``Clock`` is not ``clock.py`` on macOS or Windows."""
    base = root / PACKAGE / module
    if not base.is_dir():
        return False
    entries = {entry.name: entry for entry in base.iterdir()}
    package = entries.get(name)
    return f"{name}.py" in entries or (package is not None and (package / "__init__.py").is_file())


def _python_files(root: Path) -> Iterator[Path]:
    for top in SCANNED_DIRS:
        directory = root / top
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.py")):
            rel = path.relative_to(root)
            if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
                continue
            yield path


def check_file(root: Path, path: Path) -> list[Violation]:
    rel = path.relative_to(root)
    in_harness = rel.parts[0] == PACKAGE
    own = _owning_module(rel)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(rel))
    found: list[Violation] = []

    def visit(line: int, dotted: str, from_names: list[str]) -> None:
        parts = dotted.split(".")
        if in_harness and parts[0] == APP_PACKAGE:
            found.append(Violation(rel, line, dotted, "harness must not depend on the app layer"))
            return
        if parts[0] != PACKAGE or len(parts) < 2 or parts[1] == own:
            return
        target = parts[1]
        interface = f"{PACKAGE}.{target}"
        if len(parts) > 2:
            found.append(
                Violation(rel, line, dotted, f"import {interface} (its interface), not internals")
            )
            return
        for name in from_names:
            if _is_submodule(root, target, name):
                found.append(
                    Violation(
                        rel,
                        line,
                        f"{dotted}.{name}",
                        f"{name} is an internal submodule; re-export what you need from "
                        f"{interface}",
                    )
                )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                visit(node.lineno, alias.name, [])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            visit(node.lineno, node.module, [alias.name for alias in node.names])
    return found


def check(root: Path) -> list[Violation]:
    violations: list[Violation] = []
    for path in _python_files(root):
        violations.extend(check_file(root, path))
    return violations


def main(argv: list[str]) -> int:
    root = Path(argv[0]).resolve() if argv else Path.cwd()
    violations = check(root)
    for violation in violations:
        print(violation)
    if violations:
        print(f"{len(violations)} module-boundary violation(s).")
        return 1
    print("Module boundaries OK.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
