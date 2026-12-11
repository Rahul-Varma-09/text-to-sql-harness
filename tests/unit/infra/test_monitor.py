"""InfraMonitor: every probe at once, each bounded, none able to fail the others; what it
reports never carries a secret."""

import asyncio
import time
from datetime import UTC, datetime

import pytest

from harness.core import FakeClock
from harness.infra import InfraMonitor, Probe, endpoint, scrub

CLOCK = FakeClock(datetime(2026, 12, 10, 9, 30, tzinfo=UTC))


def probe(key: str, check: object = None, **extra: object) -> Probe:
    return Probe(key=key, name=key.title(), kind="metadata", check=check, **extra)  # type: ignore[arg-type]


async def answers() -> str:
    return "PostgreSQL 17.2"


async def refuses() -> str:
    raise ConnectionError("connection refused by 127.0.0.1:5432")


async def hangs() -> str:
    await asyncio.sleep(10)
    return "never"


async def test_each_component_reports_its_own_state() -> None:
    monitor = InfraMonitor(
        [
            probe("metadata", answers, target="127.0.0.1:5432", required=True),
            probe("source", refuses),
            probe("cube", reason="CUBE_API_URL is empty"),
            probe("llm", reason="replayed", state_without_check="not_probed"),
        ],
        timeout_s=1,
        clock=CLOCK,
    )
    report = await monitor.check()
    assert report.checked_at == CLOCK.now()
    assert report.timeout_s == 1
    states = {c.key: (c.state, c.detail) for c in report.components}
    assert states == {
        "metadata": ("up", "PostgreSQL 17.2"),
        "source": ("down", "ConnectionError: connection refused by 127.0.0.1:5432"),
        "cube": ("not_configured", "CUBE_API_URL is empty"),
        "llm": ("not_probed", "replayed"),
    }
    up = report.components[0]
    assert up.target == "127.0.0.1:5432"
    assert up.required
    assert up.latency_ms is not None
    assert report.components[2].latency_ms is None


async def test_checks_run_at_once_and_a_hung_one_times_out() -> None:
    monitor = InfraMonitor(
        [probe("a", hangs), probe("b", hangs), probe("c", answers)], timeout_s=0.2, clock=CLOCK
    )
    started = time.monotonic()
    report = await monitor.check()
    assert time.monotonic() - started < 1
    assert [c.state for c in report.components] == ["down", "down", "up"]
    assert report.components[0].detail == "no answer within 0.2s"


async def test_secrets_never_reach_the_report() -> None:
    async def leaks() -> str:
        raise RuntimeError("auth failed for redis://default:hunter2@cache:6379 using hunter2")

    monitor = InfraMonitor([probe("cache", leaks)], timeout_s=1, clock=CLOCK, secrets=["hunter2"])
    (status,) = (await monitor.check()).components
    assert "hunter2" not in status.detail
    assert "redis://***@cache:6379" in status.detail


async def test_an_error_without_a_message_is_named() -> None:
    async def silent() -> str:
        raise OSError

    monitor = InfraMonitor([probe("x", silent)], timeout_s=1, clock=CLOCK)
    assert (await monitor.check()).components[0].detail == "OSError"


def test_probe_keys_are_unique() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        InfraMonitor([probe("a"), probe("a")], timeout_s=1, clock=CLOCK)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:6333", "127.0.0.1:6333"),
        ("redis://user:secret@cache.internal:6379/0", "cache.internal:6379"),
        ("https://llm.internal/v1", "llm.internal"),
        ("db.internal:5432", "db.internal:5432"),
        ("", None),
        (None, None),
    ],
)
def test_endpoint_keeps_only_host_and_port(url: str | None, expected: str | None) -> None:
    assert endpoint(url) == expected


def test_scrub_masks_user_info_and_secrets() -> None:
    assert scrub("amqp://guest:pw@mq:5672 pw", ["pw"]) == "amqp://***@mq:5672 ***"
