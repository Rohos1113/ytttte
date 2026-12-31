import asyncio

import pytest

from app.services.plan_cinema.nodes import _run_in_batches


@pytest.mark.asyncio
async def test_rolling_four_starts_fifth_before_first_finishes_and_serializes_sql():
    four_started = asyncio.Event()
    fifth_started = asyncio.Event()
    release_slow = asyncio.Event()
    started = []
    committed = []
    active_workers = maximum_workers = 0
    active_commits = maximum_commits = 0

    async def worker(item):
        nonlocal active_workers, maximum_workers
        active_workers += 1
        maximum_workers = max(maximum_workers, active_workers)
        started.append(item)
        if len(started) == 4:
            four_started.set()
        try:
            if item in (1, 2):
                await release_slow.wait()
            elif item in (3, 4):
                await four_started.wait()
            elif item == 5:
                fifth_started.set()
            return item
        finally:
            active_workers -= 1

    async def commit(item):
        nonlocal active_commits, maximum_commits
        active_commits += 1
        maximum_commits = max(maximum_commits, active_commits)
        await asyncio.sleep(0)
        committed.append(item)
        active_commits -= 1

    task = asyncio.create_task(_run_in_batches(
        list(range(1, 8)), worker, commit, size=4, stagger=0,
        commit_as_completed=True, rolling=True,
    ))
    try:
        await asyncio.wait_for(fifth_started.wait(), timeout=2)
        assert not release_slow.is_set()
        assert 1 not in committed and 2 not in committed
        assert maximum_workers == 4
        release_slow.set()
        assert set(await task) == set(range(1, 8))
        assert set(committed) == set(range(1, 8))
        assert maximum_commits == 1
    finally:
        release_slow.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_rolling_worker_error_still_runs_remaining_queue_before_raise():
    started = []
    finished = []
    committed = []

    async def worker(item):
        started.append(item)
        await asyncio.sleep(0)
        finished.append(item)
        if item == 1:
            raise RuntimeError("rolling worker failed")
        return item

    async def commit(item):
        committed.append(item)

    with pytest.raises(RuntimeError, match="rolling worker failed"):
        await _run_in_batches(
            list(range(1, 10)), worker, commit, size=4, stagger=0,
            commit_as_completed=True, rolling=True,
        )
    assert set(started) == set(range(1, 10))
    assert set(finished) == set(range(1, 10))
    assert set(committed) == set(range(2, 10))


@pytest.mark.asyncio
async def test_successes_commit_before_blocked_sibling_failure_without_parallel_sql():
    release_failure = asyncio.Event()
    two_committed = asyncio.Event()
    committed = []
    active_commits = 0
    maximum_commits = 0

    async def worker(item):
        if item == 3:
            await release_failure.wait()
            raise RuntimeError("blocked sibling failed")
        return item

    async def commit(item):
        nonlocal active_commits, maximum_commits
        active_commits += 1
        maximum_commits = max(maximum_commits, active_commits)
        await asyncio.sleep(0)
        committed.append(item)
        active_commits -= 1
        if len(committed) == 2:
            two_committed.set()

    task = asyncio.create_task(_run_in_batches(
        [1, 2, 3], worker, commit, size=3, stagger=0, commit_as_completed=True,
    ))
    try:
        await asyncio.wait_for(two_committed.wait(), timeout=2)
        assert set(committed) == {1, 2}
        assert not task.done()
        release_failure.set()
        with pytest.raises(RuntimeError, match="blocked sibling failed"):
            await task
        assert maximum_commits == 1
    finally:
        release_failure.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_default_other_nodes_wait_for_whole_batch_and_commit_input_order():
    release_first = asyncio.Event()
    second_finished = asyncio.Event()
    committed = []

    async def worker(item):
        if item == 1:
            await release_first.wait()
        else:
            second_finished.set()
        return item

    async def commit(item):
        committed.append(item)

    task = asyncio.create_task(_run_in_batches([1, 2], worker, commit, size=2, stagger=0))
    try:
        await asyncio.wait_for(second_finished.wait(), timeout=2)
        assert committed == []
        release_first.set()
        assert await task == [1, 2]
        assert committed == [1, 2]
    finally:
        release_first.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_streaming_keeps_next_batch_barrier_and_commits_completion_order():
    release_first = asyncio.Event()
    second_committed = asyncio.Event()
    started = []
    committed = []

    async def worker(item):
        started.append(item)
        if item == 1:
            await release_first.wait()
        return item

    async def commit(item):
        committed.append(item)
        if item == 2:
            second_committed.set()

    task = asyncio.create_task(_run_in_batches(
        [1, 2, 3, 4], worker, commit, size=2, stagger=0, commit_as_completed=True,
    ))
    try:
        await asyncio.wait_for(second_committed.wait(), timeout=2)
        assert started == [1, 2]
        assert committed == [2]
        release_first.set()
        result = await task
        assert committed[:2] == [2, 1]
        assert set(result) == {1, 2, 3, 4}
        assert started == [1, 2, 3, 4]
    finally:
        release_first.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_commit_failure_cancels_and_drains_pending_worker():
    pending_started = asyncio.Event()
    pending_finished = asyncio.Event()
    never_release = asyncio.Event()

    async def worker(item):
        if item == 1:
            await pending_started.wait()
            return item
        pending_started.set()
        try:
            await never_release.wait()
        finally:
            pending_finished.set()
        return item

    async def commit(item):
        raise RuntimeError("write failed")

    with pytest.raises(RuntimeError, match="write failed"):
        await asyncio.wait_for(_run_in_batches(
            [1, 2], worker, commit, size=2, stagger=0, commit_as_completed=True,
        ), timeout=2)
    assert pending_finished.is_set()


@pytest.mark.asyncio
async def test_failed_worker_does_not_cancel_slow_successful_sibling():
    release_success = asyncio.Event()
    failed = asyncio.Event()
    committed = []

    async def worker(item):
        if item == 1:
            failed.set()
            raise RuntimeError("first failed")
        await release_success.wait()
        return item

    async def commit(item):
        committed.append(item)

    task = asyncio.create_task(_run_in_batches(
        [1, 2], worker, commit, size=2, stagger=0, commit_as_completed=True,
    ))
    try:
        await asyncio.wait_for(failed.wait(), timeout=2)
        release_success.set()
        with pytest.raises(RuntimeError, match="first failed"):
            await task
        assert committed == [2]
    finally:
        release_success.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
