"""T0 check for ground rule 2: nothing that belongs in .env is written into code.

Scans Python under harness/, app/, adapters/ and scripts/ for string and number literals that
look like configuration:

- URLs and DSNs (``scheme://...``) and libpq-style DSNs (``host=... dbname=...``)
- hosts (``localhost``, IPv4 addresses, ``host:port``, domain names on common TLDs)
- ports (an integer assigned to, or passed as, anything named ``*port*``)
- API paths (``/api/v1/ask``)
- model IDs (``claude-...``, ``gpt-...``, ``gemini-...``)

Exempt: ``harness/config/`` (the settings module), ``tests/`` (fixtures), docstrings, any
line ending in ``# hardcode-ok: <reason>``, and endpoint paths given to a router's route
decorator (``@router.get("/login")``): route *prefixes* come from settings, while the paths
inside a router are the API contract defined in code. Only the API-path kind is exempt
there; a URL or host in the same position is still reported.

Usage: python scripts/check_hardcoded.py [REPO_ROOT]
"""

import ast
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

SCANNED_DIRS = ("harness", "app", "adapters", "testkit", "scripts")
EXEMPT_PREFIXES = (Path("harness/config"),)
PRAGMA = re.compile(r"#\s*hardcode-ok:\s*\S")

_TLDS = r"(?:com|net|org|io|ai|dev|in|cloud|internal|local|localhost)"
_HOST = (
    r"^(?:localhost|\d{1,3}(?:\.\d{1,3}){3}|[a-z0-9-]+(?:\.[a-z0-9-]+)*\."
    + _TLDS
    + r")(?::\d{1,5})?$"
)
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("URL or DSN", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/]", re.IGNORECASE)),
    ("libpq DSN", re.compile(r"\b(?:host|dbname|user|password)=\S+.*\b(?:host|dbname|port)=")),
    ("host", re.compile(_HOST, re.IGNORECASE)),
    ("host:port", re.compile(r"^[a-z0-9.-]*:\d{2,5}$", re.IGNORECASE)),
    ("API path", re.compile(r"^/[a-z0-9_-]+(?:/[a-z0-9_{}.-]*)*$", re.IGNORECASE)),
    ("model ID", re.compile(r"\b(?:claude|gpt|gemini|llama|mistral)-[a-z0-9.-]*\d", re.IGNORECASE)),
)


@dataclass(frozen=True)
class Finding:
    path: Path
    line: int
    kind: str
    literal: str

    def __str__(self) -> str:
        return (
            f"{self.path}:{self.line}: {self.kind} literal {self.literal!r}; "
            "move it to .env.example and Settings"
        )


ROUTE_DECORATORS = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket"}
)


def _route_paths(nodes: Sequence[ast.AST]) -> set[int]:
    """ids of string constants that are the path of a route *decorator*:
    ``@<router>.<method>("/path")`` on a function. Calls elsewhere are not exempt."""
    found: set[int] = set()
    for node in nodes:
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            if not (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr in ROUTE_DECORATORS
            ):
                continue
            if decorator.args and isinstance(decorator.args[0], ast.Constant):
                found.add(id(decorator.args[0]))
            for keyword in decorator.keywords:
                if keyword.arg == "path" and isinstance(keyword.value, ast.Constant):
                    found.add(id(keyword.value))
    return found


def _docstring_nodes(tree: ast.Module, nodes: Sequence[ast.AST]) -> set[int]:
    owners = [tree, *(n for n in nodes if isinstance(n, _DOC_OWNERS))]
    found: set[int] = set()
    for owner in owners:
        body = getattr(owner, "body", [])
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            found.add(id(body[0].value))
    return found


_DOC_OWNERS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _names_port(target: ast.expr | str | None) -> bool:
    if isinstance(target, str):
        name = target
    elif isinstance(target, ast.Name):
        name = target.id
    elif isinstance(target, ast.Attribute):
        name = target.attr
    else:
        return False
    return "port" in name.lower()


def _port_literals(nodes: Sequence[ast.AST]) -> Iterator[ast.Constant]:
    for node in nodes:
        value: ast.expr | None = None
        if (
            (isinstance(node, ast.Assign) and any(_names_port(t) for t in node.targets))
            or (isinstance(node, ast.AnnAssign) and _names_port(node.target))
            or (isinstance(node, ast.keyword) and _names_port(node.arg))
        ):
            value = node.value
        if (
            isinstance(value, ast.Constant)
            and type(value.value) is int
            and 1 <= value.value <= 65535
        ):
            yield value


def check_source(source: str, rel: Path) -> list[Finding]:
    tree = ast.parse(source, filename=str(rel))
    lines = source.splitlines()
    nodes = list(ast.walk(tree))  # walked once: the repository check runs in the unit tier
    docstrings = _docstring_nodes(tree, nodes)
    route_paths = _route_paths(nodes)

    def allowed(line: int) -> bool:
        return 0 < line <= len(lines) and bool(PRAGMA.search(lines[line - 1]))

    findings: list[Finding] = []
    for node in nodes:
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if id(node) in docstrings or allowed(node.lineno):
            continue
        for kind, pattern in PATTERNS:
            if pattern.search(node.value):
                if not (kind == "API path" and id(node) in route_paths):
                    findings.append(Finding(rel, node.lineno, kind, node.value))
                break
    for node in _port_literals(nodes):
        if not allowed(node.lineno):
            findings.append(Finding(rel, node.lineno, "port", str(node.value)))
    return sorted(findings, key=lambda f: (f.line, f.kind))


def _python_files(root: Path) -> Iterator[Path]:
    for top in SCANNED_DIRS:
        directory = root / top
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.py")):
            rel = path.relative_to(root)
            if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
                continue
            if any(rel.is_relative_to(prefix) for prefix in EXEMPT_PREFIXES):
                continue
            yield path


def check(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in _python_files(root):
        findings.extend(check_source(path.read_text(encoding="utf-8"), path.relative_to(root)))
    return findings


def main(argv: list[str]) -> int:
    root = Path(argv[0]).resolve() if argv else Path.cwd()
    findings = check(root)
    for finding in findings:
        print(finding)
    if findings:
        print(f"{len(findings)} hardcoded configuration literal(s).")
        return 1
    print("No hardcoded configuration literals.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
