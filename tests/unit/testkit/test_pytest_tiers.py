"""The tier plugin: a slow unit test fails the build, budgets cap a tier, phases filter.

Each case runs pytest in a subprocess on a throwaway project, so its timeouts never touch
this test's own (the explicit marker overrides the 1 s unit limit for these meta-tests)."""

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SLOW = "import time\n\ndef test_slow() -> None:\n    time.sleep({seconds})\n"
QUICK = "def test_quick() -> None:\n    assert True\n"

pytestmark = pytest.mark.timeout(60)


@pytest.fixture
def project(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> pytest.Pytester:
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    pytester.makeini(
        "[pytest]\n"
        "markers =\n    unit\n    contract\n    integration\n    phase(n)\n    eval\n"
        "tier_timeouts =\n    unit=0.3\n    integration=5\n"
        "tier_budgets =\n    unit=0.5\n"
    )
    return pytester


# plugins these runs don't need, kept out because each subprocess pays for importing them
UNUSED_PLUGINS = ("no:playwright", "no:base_url", "no:hypothesispytest", "no:anyio")


def _run(project: pytest.Pytester, *args: str) -> pytest.RunResult:
    unused = [arg for plugin in UNUSED_PLUGINS for arg in ("-p", plugin)]
    return project.runpytest_subprocess(
        "-p", "testkit.pytest_tiers", "-p", "no:cacheprovider", *unused, *args
    )


def test_a_slow_unit_test_fails_the_build(project: pytest.Pytester) -> None:
    project.makepyfile(**{"tests/unit/test_slow": SLOW.format(seconds=0.6)})
    result = _run(project)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*Timeout*"])


def test_tier_timeouts_can_be_switched_off_for_recording(project: pytest.Pytester) -> None:
    project.makepyfile(**{"tests/unit/test_slow": SLOW.format(seconds=0.6)})
    _run(project, "--no-tier-timeouts").assert_outcomes(passed=1)


def test_the_same_test_passes_in_a_slower_tier(project: pytest.Pytester) -> None:
    project.makepyfile(**{"tests/integration/test_slow": SLOW.format(seconds=0.6)})
    _run(project).assert_outcomes(passed=1)


def test_an_explicit_timeout_marker_wins(project: pytest.Pytester) -> None:
    source = (
        "import time\nimport pytest\n\n"
        "@pytest.mark.timeout(5)\ndef test_slow() -> None:\n    time.sleep(0.6)\n"
    )
    project.makepyfile(**{"tests/unit/test_marked": source})
    _run(project).assert_outcomes(passed=1)


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_a_tier_over_budget_fails_the_run(project: pytest.Pytester, workers: list[str]) -> None:
    for name in ("a", "b", "c"):
        project.makepyfile(**{f"tests/unit/test_{name}": SLOW.format(seconds=0.2)})
    result = _run(project, *workers)
    result.assert_outcomes(passed=3)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*TIME BUDGET EXCEEDED: unit tests took*budget 0.5s*"])


def test_within_budget_passes(project: pytest.Pytester) -> None:
    project.makepyfile(**{"tests/unit/test_q": QUICK})
    assert _run(project).ret == pytest.ExitCode.OK


def test_a_test_outside_the_tier_directories_is_refused(project: pytest.Pytester) -> None:
    project.makepyfile(**{"tests/misc/test_q": QUICK})
    result = _run(project)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*tests must live under one of*"])


def test_phase_option_selects_one_phase(project: pytest.Pytester) -> None:
    project.makepyfile(**{"tests/phase/p1/test_one": QUICK, "tests/phase/p2/test_two": QUICK})
    result = _run(project, "--phase", "2", "-m", "phase")
    result.assert_outcomes(passed=1, deselected=1)
