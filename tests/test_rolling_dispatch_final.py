"""Event-controlled rolling queue regressions (no network/database)."""
import asyncio

import pytest

from app.services.plan_cinema.nodes import _run_in_batches


@pytest.mark.asyncio
@pytest.mark.parametrize('requested_size', [4, 9])
async def test_rolling_starts_fifth_when_second_finishes_before_first(requested_size):
    releases = [asyncio.Event() for _ in range(6)]
    started = [asyncio.Event() for _ in range(6)]
    active = 0
    maximum = 0
    commits = []
    commit_active = 0
    async def worker(item):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        started[item].set()
        try:
            await releases[item].wait()
            return item
        finally:
            active -= 1
    async def commit(item):
        nonlocal commit_active
        commit_active += 1
        assert commit_active == 1
        await asyncio.sleep(0)
        commits.append(item)
        commit_active -= 1
    task = asyncio.create_task(_run_in_batches(range(6), worker, commit, size=requested_size,
        stagger=0, rolling=True))
    try:
        await asyncio.wait_for(asyncio.gather(*(e.wait() for e in started[:4])), 1)
        assert not started[4].is_set()
        releases[1].set()
        await asyncio.wait_for(started[4].wait(), 1)
        assert not releases[0].is_set()
        assert 1 in commits
        assert maximum == 4
        for event in releases:
            event.set()
        result = await asyncio.wait_for(task, 1)
        assert sorted(result) == list(range(6))
        assert sorted(commits) == list(range(6))
        assert active == 0
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_rolling_cancel_cleans_all_inflight_workers():
    started = asyncio.Event()
    active = 0
    cleaned = []
    async def worker(item):
        nonlocal active
        active += 1
        if active == 4:
            started.set()
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1
            cleaned.append(item)
    async def commit(item):
        pytest.fail('cancelled workers must not commit')
    task = asyncio.create_task(_run_in_batches(range(8), worker, commit,
        size=4, stagger=0, rolling=True))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert active == 0
    assert sorted(cleaned) == list(range(4))
