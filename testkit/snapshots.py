"""Snapshot files: generated text compared with a reviewed copy in the repository.

A test compares what it generated with the files in a snapshot directory; any difference
(changed, missing or extra file) fails with a diff. ``pytest --update-snapshots`` rewrites
the directory instead, and the change is reviewed like code.
"""

import difflib
from collections.abc import Mapping
from pathlib import Path

import pytest


def assert_snapshot(
    request: pytest.FixtureRequest, directory: Path, files: Mapping[str, str]
) -> None:
    if request.config.getoption("--update-snapshots"):
        directory.mkdir(parents=True, exist_ok=True)
        for stale in directory.iterdir():
            if stale.name not in files:
                stale.unlink()
        for name, text in files.items():
            (directory / name).write_text(text, encoding="utf-8")
        return
    stored = {p.name: p.read_text(encoding="utf-8") for p in sorted(directory.glob("*"))}
    problems: list[str] = []
    for name in sorted(stored.keys() - files.keys()):
        problems.append(f"{name}: in the snapshot, no longer generated")
    for name in sorted(files.keys() - stored.keys()):
        problems.append(f"{name}: generated, not in the snapshot")
    for name in sorted(files.keys() & stored.keys()):
        if files[name] != stored[name]:
            diff = difflib.unified_diff(
                stored[name].splitlines(keepends=True),
                files[name].splitlines(keepends=True),
                fromfile=f"snapshot/{name}",
                tofile=f"generated/{name}",
            )
            problems.append("".join(diff))
    if problems:
        pytest.fail(
            "generated files differ from the snapshot in "
            f"{directory} (run pytest --update-snapshots to accept):\n" + "\n".join(problems),
            pytrace=False,
        )
