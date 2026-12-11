"""What a backend image checks when it is built (``Dockerfile.backend``): every module imports,
every installed adapter loads, and every skill and file the image ships parses. A package
missing from the lock, a bad entry point or a broken SKILL.md then fails the build, not the
container start.

Settings can't be loaded at build time (no environment yet), so the shipped files' paths are
arguments, the same paths as the settings that name them::

    python -m app.image_check --skills skills --prices config/llm_prices.toml \\
        --rules insights/rules --monitors insights/monitors.yaml --series forecast/series.yaml
"""

import argparse
import importlib
import pkgutil
import sys
from collections.abc import Iterable, Sequence
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path

import app
import harness
from harness.forecast import load_series
from harness.insights import load_monitors, load_rules
from harness.observability import load_prices
from harness.skills import parse_skill

ENTRY_POINT_PREFIX = "t2s."
"""Adapters register under ``t2s.<port>`` entry point groups (``t2s.sources`` and the like)."""

BUILDS_THE_APP = frozenset({"app.__main__", "app.main", "app.worker"})
"""Modules that build the app as they are imported, so need settings: left out here."""

SKILL_FILE = "SKILL.md"


def modules() -> list[str]:
    """Every module of the app and the harness, imported; their names."""
    names = []
    for package in (app, harness):
        for found in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
            if found.name not in BUILDS_THE_APP:
                importlib.import_module(found.name)
                names.append(found.name)
    return names


def adapters(points: Iterable[EntryPoint] | None = None) -> list[str]:
    """Every installed adapter's factory (of ``points``, default the installed entry points),
    loaded; ``group:name`` of each."""
    loaded = []
    for point in entry_points() if points is None else points:
        if point.group.startswith(ENTRY_POINT_PREFIX):
            point.load()
            loaded.append(f"{point.group}:{point.name}")
    if not loaded:
        raise RuntimeError(f"no {ENTRY_POINT_PREFIX}* entry points: the adapters aren't installed")
    return loaded


def skills(directory: Path) -> list[str]:
    """Every skill folder's SKILL.md, parsed; ``name@version`` of each."""
    found = sorted(directory.glob(f"*/{SKILL_FILE}"))
    if not found:
        raise RuntimeError(f"no */{SKILL_FILE} under {directory}")
    return [parse_skill(f.read_bytes(), str(f), name=f.parent.name).ref for f in found]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--skills", type=Path, required=True, help="SKILLS_DIR")
    parser.add_argument("--prices", type=Path, required=True, help="LLM_PRICES_FILE")
    parser.add_argument("--rules", type=Path, required=True, help="INSIGHTS_RULES_DIR")
    parser.add_argument("--monitors", type=Path, required=True, help="INSIGHTS_MONITORS_FILE")
    parser.add_argument("--series", type=Path, required=True, help="FORECAST_SERIES_FILE")
    args = parser.parse_args(argv)
    print(f"{len(modules())} modules import")
    print(f"{len(adapters())} adapters load")
    print(f"skills parse: {', '.join(skills(args.skills))}")
    load_prices(args.prices)
    load_rules(args.rules)
    load_monitors(args.monitors)
    load_series(args.series)
    print("prices, insight rules, monitors and forecast series parse")
    return 0


if __name__ == "__main__":
    sys.exit(main())
