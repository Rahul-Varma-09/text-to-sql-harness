"""RefreshGate: rebuilds of what derives from the semantic store run one at a time; requests
made during a run fold into one more run after it, which rebuilds the value index when any of
them asked for it."""

import asyncio

from app.refresh_gate import RefreshGate


class Work:
    """Records each run and how many ran at once; each run waits until released."""

    def __init__(self) -> None:
        self.runs: list[bool] = []
        self.active = 0
        self.most_at_once = 0
        self.release = asyncio.Event()

    async def __call__(self, values: bool) -> None:
        self.active += 1
        self.most_at_once = max(self.most_at_once, self.active)
        self.runs.append(values)
        await self.release.wait()
        self.active -= 1


async def test_a_request_runs_the_work() -> None:
    gate, work = RefreshGate(), Work()
    work.release.set()
    await gate.request(work, values=False)
    assert work.runs == [False]
    assert not gate.running


async def test_overlapping_requests_fold_into_one_more_run() -> None:
    gate, work = RefreshGate(), Work()
    first = asyncio.create_task(gate.request(work, values=False))
    await asyncio.sleep(0)
    assert gate.running
    for _ in range(9):  # ten quick certifications
        await gate.request(work, values=False)  # returns at once: the run takes it over
    work.release.set()
    await first
    assert work.runs == [False, False]  # the first, then one for the nine
    assert work.most_at_once == 1


async def test_the_follow_up_rebuilds_values_when_any_request_asked() -> None:
    gate, work = RefreshGate(), Work()
    first = asyncio.create_task(gate.request(work, values=False))
    await asyncio.sleep(0)
    await gate.request(work, values=False)
    await gate.request(work, values=True)  # an entity saved: its dimensions may have changed
    await gate.request(work, values=False)
    work.release.set()
    await first
    assert work.runs == [False, True]


async def test_a_request_after_a_run_runs_again() -> None:
    gate, work = RefreshGate(), Work()
    work.release.set()
    await gate.request(work, values=True)
    await gate.request(work, values=False)
    assert work.runs == [True, False]
