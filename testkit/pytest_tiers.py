"""Pytest plugin: test tiers by directory, per-test timeouts, and per-tier time budgets.

- A test's tier is its directory under ``tests/``: unit (T1), contract (T2), integration (T3),
  phase/p<n> (T4, marker ``phase(n)``), evals (T5). A test anywhere else is a usage error.
- ``tier_timeouts`` (ini) gives every test in a tier a pytest-timeout limit; a test that
  runs longer fails. An explicit ``@pytest.mark.timeout`` on a test wins.
- ``tier_budgets`` (ini) caps the summed duration of each tier's tests in one run; going
  over fails the session, so the suite cannot slowly creep past its budget.
- ``--phase N`` keeps only phase(N) tests (``make test-phase P=N``).
"""

from collections import defaultdict
from pathlib import Path

import pytest

TIER_BY_DIR = {
    "unit": "unit",
    "contract": "contract",
    "integration": "integration",
    "evals": "eval",
}
PHASE_DIR = "phase"
TESTS_DIR = "tests"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini(
        "tier_timeouts",
        "Per-test timeout in seconds by tier, as tier=seconds lines",
        type="linelist",
        default=[],
    )
    parser.addini(
        "tier_budgets",
        "Summed test duration budget in seconds by tier, as tier=seconds lines",
        type="linelist",
        default=[],
    )
    parser.addoption("--phase", type=int, default=None, help="Run only phase(N) exit tests")
    parser.addoption(
        "--no-tier-timeouts",
        action="store_true",
        default=False,
        help="Skip the per-tier timeouts (make record: live model calls take seconds)",
    )
    parser.addoption(
        "--update-snapshots",
        action="store_true",
        default=False,
        help="Rewrite snapshot files (testkit.snapshots) instead of comparing with them",
    )


def _seconds(lines: list[str], name: str) -> dict[str, float]:
    parsed: dict[str, float] = {}
    for line in lines:
        tier, sep, value = line.partition("=")
        if not sep:
            raise pytest.UsageError(f"{name}: expected tier=seconds, got {line!r}")
        parsed[tier.strip()] = float(value)
    return parsed


def tier_of(rel: Path) -> tuple[str, int | None]:
    """(tier, phase number) for a path relative to ``tests/``."""
    top = rel.parts[0]
    if top in TIER_BY_DIR:
        return TIER_BY_DIR[top], None
    if top == PHASE_DIR and len(rel.parts) > 2 and rel.parts[1][1:].isdigit():
        return "phase", int(rel.parts[1][1:])
    allowed = ", ".join([*(f"{TESTS_DIR}/{d}/" for d in TIER_BY_DIR), f"{TESTS_DIR}/phase/p<n>/"])
    raise pytest.UsageError(f"{rel}: tests must live under one of {allowed}")


_TIER_PROPERTY = "t2s_tier"


class TierBudgets:
    """Sums test durations per tier and fails the session when a tier goes over budget.

    Tiers ride on ``user_properties`` so reports from xdist workers carry them to the
    controller, which is the only process that enforces."""

    def __init__(self, limits: dict[str, float]) -> None:
        self.limits = limits
        self.spent: dict[str, float] = defaultdict(float)
        self.over: dict[str, float] = {}

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        tier = dict(report.user_properties).get(_TIER_PROPERTY)
        if isinstance(tier, str):
            self.spent[tier] += report.duration

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if hasattr(session.config, "workerinput"):
            return
        self.over = {
            tier: spent
            for tier, spent in self.spent.items()
            if tier in self.limits and spent > self.limits[tier]
        }
        if self.over and exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        for tier, spent in sorted(self.over.items()):
            terminalreporter.write_line(
                f"TIME BUDGET EXCEEDED: {tier} tests took {spent:.1f}s in total "
                f"(budget {self.limits[tier]:g}s); speed them up or move them to a slower tier",
                red=True,
                bold=True,
            )


def pytest_configure(config: pytest.Config) -> None:
    limits = _seconds(config.getini("tier_budgets"), "tier_budgets")
    config.pluginmanager.register(TierBudgets(limits), "t2s-tier-budgets")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    tests_root = config.rootpath / TESTS_DIR
    timeouts = _seconds(config.getini("tier_timeouts"), "tier_timeouts")
    wanted_phase = config.getoption("--phase")
    no_timeouts = bool(config.getoption("--no-tier-timeouts"))
    selected, deselected = [], []
    for item in items:
        if not item.path.is_relative_to(tests_root):
            selected.append(item)
            continue
        tier, phase = tier_of(item.path.relative_to(tests_root))
        item.user_properties.append((_TIER_PROPERTY, tier))
        marker = pytest.mark.phase(phase) if phase is not None else getattr(pytest.mark, tier)
        item.add_marker(marker)
        if not no_timeouts and tier in timeouts and item.get_closest_marker("timeout") is None:
            item.add_marker(pytest.mark.timeout(timeouts[tier]))
        if wanted_phase is not None and phase != wanted_phase:
            deselected.append(item)
        else:
            selected.append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected
