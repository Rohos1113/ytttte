"""Project media limits apply across nodes, media kinds and provider adapters."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.services import media_limiter as ml


@pytest.fixture(autouse=True)
def reset_pools():
    ml._PROJECT_POOLS.clear()
    yield
    ml._PROJECT_POOLS.clear()


async def tick() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def test_images_and_videos_share_project_capacity(monkeypatch):
    from app.services import media_ledger as ledger

    monkeypatch.setattr(ml, "_project_limit", AsyncMock(return_value=2))
    monkeypatch.setattr(ledger, "record", AsyncMock())
    gate = asyncio.Event()
    started = []

    async def generate(provider, kind, project_id=7):
        async with ledger.media_call(provider, kind, project_id=project_id):
            started.append((provider, kind, project_id))
            await gate.wait()

    tasks = [asyncio.create_task(generate("outsee", "image")),
             asyncio.create_task(generate("kie", "video")),
             asyncio.create_task(generate("minimax", "image")),
             asyncio.create_task(generate("outsee", "video", 8))]
    try:
        await tick()
        assert sum(pid == 7 for _, _, pid in started) == 2
        assert sum(pid == 8 for _, _, pid in started) == 1
        assert ml.project_media_busy(7) == 2
        gate.set()
        await asyncio.gather(*tasks)
        assert len(started) == 4
        assert ml.project_media_busy(7) == 0
    finally:
        gate.set()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_nested_same_task_and_child_task_get_distinct_slots(monkeypatch):
    monkeypatch.setattr(ml, "_project_limit", AsyncMock(return_value=1))
    entered = asyncio.Event()

    async def child():
        async with ml.acquire_project_media_slot(7):
            entered.set()

    async with ml.acquire_project_media_slot(7):
        async with ml.acquire_project_media_slot(7):
            assert ml.project_media_busy(7) == 1
        task = asyncio.create_task(child())
        await tick()
        assert not entered.is_set()
    await asyncio.wait_for(task, 1)
    assert entered.is_set()


async def test_resize_retains_holders_and_wakes_waiters():
    pool = ml.MediaLimiter(2)
    gate = asyncio.Event()
    started = []

    async def generate(n):
        async with pool:
            started.append(n)
            await gate.wait()

    tasks = [asyncio.create_task(generate(i)) for i in range(3)]
    try:
        await tick()
        assert len(started) == 2
        pool.resize(1)
        await tick()
        assert len(started) == 2
        assert pool.busy == 2
        gate.set()
        await asyncio.gather(*tasks)
        assert pool.busy == 0
    finally:
        gate.set()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_cancelled_waiter_and_failed_holder_do_not_leak():
    pool = ml.MediaLimiter(1)
    async with pool:
        waiting = asyncio.create_task(pool.acquire())
        await tick()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert pool.busy == 1
    with pytest.raises(ValueError):
        async with pool:
            raise ValueError("provider failed")
    assert pool.busy == 0
    assert not pool._waiters


async def test_project_setting_refreshes_while_waiting(monkeypatch):
    limit = 1

    async def fresh(_pid):
        return limit

    monkeypatch.setattr(ml, "_project_limit", fresh)
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def generate():
        async with ml.acquire_project_media_slot(7):
            entered.set()
            await gate.wait()

    async with ml.acquire_project_media_slot(7):
        task = asyncio.create_task(generate())
        try:
            await tick()
            assert not entered.is_set()
            limit = 2
            await asyncio.wait_for(entered.wait(), 1)
            assert ml.project_media_busy(7) == 2
        finally:
            gate.set()
            await task


async def test_zero_blocks_provider_and_audio_remains_independent(monkeypatch):
    from app.services import media_ledger as ledger

    monkeypatch.setattr(ml, "_project_limit", AsyncMock(return_value=0))
    record = AsyncMock()
    monkeypatch.setattr(ledger, "record", record)
    with pytest.raises(ml.MediaGenerationDisabledError):
        async with ledger.media_call("kie", "video", project_id=7):
            pytest.fail("provider must not run")
    record.assert_not_awaited()
    async with ledger.media_call("elevenlabs", "tts", project_id=7):
        pass
    assert record.await_count == 1


async def test_project_limit_reads_latest_meta_and_closes_session(monkeypatch):
    import app.db as db
    from app.models import Project

    project = Project(slug="p", topic="t", meta={"outsee_streams": 3})
    closed = []

    @asynccontextmanager
    async def session():
        class ReadOnlySession:
            async def get(self, cls, pid):
                assert cls is Project and pid == 7
                return project
        try:
            yield ReadOnlySession()
        finally:
            closed.append(True)

    monkeypatch.setattr(db, "SessionLocal", session)
    assert await ml._project_limit(7) == 3
    project.meta = {"img_streams": 0}
    assert await ml._project_limit(7) == 0
    assert len(closed) == 2


async def test_create_jobs_resize_does_not_exceed_new_cap(monkeypatch, tmp_path: Path):
    from app.services import create_jobs as cj
    from app.services import generation_storage as gs

    monkeypatch.setattr(cj, "_SEMS", {})
    monkeypatch.setattr(cj, "_SEM_SIZES", {})
    monkeypatch.setattr(cj, "_JOBS", {})
    monkeypatch.setattr(cj.settings, "create_max_parallel_outsee", 2)
    monkeypatch.setattr(gs.settings, "data_dir", tmp_path)
    first_gate, second_gate = asyncio.Event(), asyncio.Event()
    first_started, second_started, third_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    active = 0
    peak = 0

    def run(started, gate):
        async def generate(path):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            started.set()
            try:
                await gate.wait()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x" * 64)
                return type("Result", (), {"file_path": path})()
            finally:
                active -= 1
        return generate

    jobs = [cj.CreateJob(str(i), "image", "test", "outsee", tmp_path / f"{i}.png", "p")
            for i in range(3)]
    async def start(job, fn):
        await cj._run_job(job, run=fn, params=None, quote=None)

    tasks = [asyncio.create_task(start(jobs[0], run(first_started, first_gate))),
             asyncio.create_task(start(jobs[1], run(second_started, second_gate)))]
    try:
        await asyncio.wait_for(first_started.wait(), 1)
        await asyncio.wait_for(second_started.wait(), 1)
        monkeypatch.setattr(cj.settings, "create_max_parallel_outsee", 1)
        tasks.append(asyncio.create_task(start(jobs[2], run(third_started, second_gate))))
        await tick()
        assert not third_started.is_set()
        first_gate.set()
        await tasks[0]
        await tick()
        assert not third_started.is_set()
        second_gate.set()
        await asyncio.gather(*tasks)
        assert third_started.is_set()
        assert peak == 2
        assert active == 0
    finally:
        first_gate.set()
        second_gate.set()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_provider_resize_preserves_same_pool(monkeypatch):
    from app.services import create_jobs as cj

    monkeypatch.setattr(cj, "_SEMS", {})
    monkeypatch.setattr(cj, "_SEM_SIZES", {})
    monkeypatch.setattr(cj.settings, "create_max_parallel_outsee", 2)
    pool = cj._semaphore("outsee")
    async with pool:
        monkeypatch.setattr(cj.settings, "create_max_parallel_outsee", 1)
        assert cj._semaphore("outsee") is pool
        assert pool.busy == 1
        assert pool.size == 1


@pytest.mark.parametrize("adapter", ["pay52_images", "vibecode_images"])
async def test_missing_ledger_adapters_obey_zero_before_network(adapter, monkeypatch, tmp_path: Path):
    import importlib

    module = importlib.import_module(f"app.bots.{adapter}")
    monkeypatch.setattr(ml, "_project_limit", AsyncMock(return_value=0))
    with pytest.raises(ml.MediaGenerationDisabledError):
        await module.generate_image("prompt", tmp_path / "result.png", project_id=7)
