"""Timed scene dispatch has no slot barrier; commits remain serialized."""
import asyncio

import pytest

from app.services.plan_cinema.nodes import _run_in_batches


@pytest.mark.asyncio
async def test_timed_dispatch_staggers_all_six_before_any_finishes():
    release = asyncio.Event()
    all_started = asyncio.Event()
    started = []
    committed = []
    active_commits = maximum_commits = 0
    coordinator = None

    async def worker(item):
        started.append((item, asyncio.get_running_loop().time()))
        if len(started) == 6:
            all_started.set()
        await release.wait()
        return item

    async def commit(item):
        nonlocal active_commits, maximum_commits
        assert asyncio.current_task() is coordinator
        active_commits += 1
        maximum_commits = max(maximum_commits, active_commits)
        await asyncio.sleep(0)
        committed.append(item)
        active_commits -= 1

    coordinator = asyncio.create_task(_run_in_batches(
        list(range(6)), worker, commit, size=4, stagger=0, launch_interval=0.03,
    ))
    try:
        await asyncio.wait_for(all_started.wait(), timeout=2)
        assert [item for item, _ in started] == list(range(6))
        assert committed == []  # Six scenes active despite size=4.
        assert all(after[1] - before[1] >= 0.008
                   for before, after in zip(started, started[1:], strict=False))
        release.set()
        assert set(await coordinator) == set(range(6))
        assert set(committed) == set(range(6))
        assert maximum_commits == 1
    finally:
        coordinator.cancel()
        await asyncio.gather(coordinator, return_exceptions=True)


@pytest.mark.asyncio
async def test_timed_dispatch_worker_failure_preserves_remaining_successes():
    committed = []

    async def worker(item):
        if item == 0:
            raise RuntimeError("scene failed")
        return item

    async def commit(item):
        committed.append(item)

    with pytest.raises(RuntimeError, match="scene failed"):
        await _run_in_batches(list(range(6)), worker, commit,
                              size=4, stagger=0, launch_interval=0.001)
    assert committed == list(range(1, 6))


@pytest.mark.asyncio
async def test_timed_dispatch_stop_cancels_worker_and_future_launches():
    first_started = asyncio.Event()
    worker_stopped = asyncio.Event()
    started = []
    committed = []

    async def worker(item):
        started.append(item)
        first_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            worker_stopped.set()

    async def commit(item):
        committed.append(item)

    task = asyncio.create_task(_run_in_batches(
        list(range(6)), worker, commit, size=4, stagger=0, launch_interval=5.0,
    ))
    await asyncio.wait_for(first_started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert worker_stopped.is_set()
    assert started == [0]
    assert committed == []
