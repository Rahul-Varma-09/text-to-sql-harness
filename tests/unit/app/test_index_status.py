"""The rebuild status the UI's progress bar reads: queued, running with a share that only
goes up and stops short of 100 until the run ends, then done or failed."""

from datetime import UTC, datetime

from app.index_status import IndexProgress
from harness.semantic import IndexRebuild, RebuildResult

AT = datetime(2026, 12, 10, tzinfo=UTC)
RESULT = IndexRebuild(cards=RebuildResult(cards=3, removed=0, by_kind={}), values=None)


def test_a_run_goes_from_queued_to_done() -> None:
    tracker = IndexProgress()
    assert tracker.status().state == "idle"
    tracker.queue()
    assert (tracker.status().state, tracker.status().values) == ("queued", True)
    progress = tracker.start(values=True, at=AT)
    assert (tracker.status().state, tracker.status().percent) == ("running", 0)
    progress.expect(4)
    progress.at("Embedding 3 cards")
    progress.advance(3)
    running = tracker.status()
    assert (running.stage, running.done, running.total, running.percent) == (
        "Embedding 3 cards",
        3,
        4,
        75,
    )
    progress.advance()
    assert tracker.status().percent == 99  # 100 only once the run has finished
    tracker.queue()  # asked again mid-run: still reported as running
    assert tracker.status().state == "running"
    tracker.finish(at=AT, result=RESULT)
    done = tracker.status()
    assert (done.state, done.percent, done.values, done.result) == ("done", 100, True, RESULT)
    assert done.started_at == done.finished_at == AT


def test_a_failed_run_says_why_and_a_follow_up_reads_as_queued() -> None:
    tracker = IndexProgress()
    progress = tracker.start(values=False, at=AT)
    progress.expect(4)
    progress.advance(1)
    tracker.finish(at=AT, result=None, error="boom")
    failed = tracker.status()
    assert (failed.state, failed.percent, failed.error) == ("failed", 25, "boom")
    tracker.start(values=False, at=AT)
    tracker.finish(at=AT, result=RESULT, more=True)
    assert tracker.status().state == "queued"
