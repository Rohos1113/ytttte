"""Параллель воркера ограничивает живые шаги и меняется во время работы."""

from __future__ import annotations

import asyncio
import contextlib

from app.models import Project, ProjectStatus


async def test_worker_applies_live_limit_and_reuses_finished_slot(monkeypatch):
    from app.db import session_scope
    from app.main import _run_worker_loop
    from app.services import advance_runner, pipeline_worker, step_cancel
    from app.services.advance_runner import AdvanceJobResult
    from app.services.noop_bot import get_worker_bot
    from app.services.runtime_streams import save_runtime_streams

    monkeypatch.setattr(pipeline_worker, "_worker_wake_event", asyncio.Event())
    monkeypatch.setattr(step_cancel, "_advance_tasks", {})
    save_runtime_streams({"worker_max_parallel": 1})
    async with session_scope() as session:
        for pid in (1, 2, 3):
            session.add(Project(id=pid, slug=f"parallel-{pid}", topic="test", status=ProjectStatus.planning,
                                auto_mode=False, meta={}))

    started = {pid: asyncio.Event() for pid in (1, 2, 3)}
    release = {pid: asyncio.Event() for pid in (1, 2, 3)}
    live: set[int] = set()
    peak = 0

    async def advance(pid, bot):
        nonlocal peak
        live.add(pid)
        peak = max(peak, len(live))
        started[pid].set()
        try:
            await release[pid].wait()
            async with session_scope() as session:
                project = await session.get(Project, pid)
                project.status = ProjectStatus.paused
            return AdvanceJobResult(pid, "planning", None)
        finally:
            live.discard(pid)

    monkeypatch.setattr(advance_runner, "advance_project_job", advance)
    worker = asyncio.create_task(_run_worker_loop(get_worker_bot(None)))
    try:
        await asyncio.wait_for(started[1].wait(), 5)
        assert step_cancel.active_advance_count() == 1
        assert not started[2].is_set()
        save_runtime_streams({"worker_max_parallel": 2})
        pipeline_worker.wake_worker()
        await asyncio.wait_for(started[2].wait(), 5)
        assert live == {1, 2}
        assert not started[3].is_set()
        # Уменьшение не убивает работу, но запрещает заполнение освободившегося слота.
        save_runtime_streams({"worker_max_parallel": 1})
        release[1].set()
        for _ in range(100):
            if step_cancel.active_advance_count() == 1:
                break
            await asyncio.sleep(0.01)
        assert live == {2}
        assert not started[3].is_set()
        release[2].set()
        await asyncio.wait_for(started[3].wait(), 5)
        assert live == {3}
        assert peak == 2
    finally:
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker
        tasks = list(step_cancel._advance_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_old_task_cleanup_does_not_unregister_replacement(monkeypatch):
    from app.services import step_cancel

    monkeypatch.setattr(step_cancel, "_advance_tasks", {})
    gate = asyncio.Event()
    old = asyncio.create_task(gate.wait())
    replacement = asyncio.create_task(gate.wait())
    try:
        step_cancel.register_advance_task(1, old)
        step_cancel.register_advance_task(1, replacement)
        step_cancel.unregister_advance_task(1, old)
        assert step_cancel.is_advance_active(1)
        assert step_cancel.active_advance_count() == 1
        step_cancel.unregister_advance_task(1, replacement)
        assert step_cancel.active_advance_count() == 0
    finally:
        gate.set()
        await asyncio.gather(old, replacement)


async def test_pipeline_preserves_worker_registration_during_postprocessing(monkeypatch):
    from app.db import session_scope
    from app.orchestrator import pipeline
    from app.services import step_cancel

    monkeypatch.setattr(step_cancel, "_advance_tasks", {})

    async def noop(*args, **kwargs):
        pass

    monkeypatch.setattr(pipeline.make_plan, "run", noop)
    monkeypatch.setattr(pipeline, "_sync_storage_after_advance", noop)
    current = asyncio.current_task()
    step_cancel.register_advance_task(1, current)
    try:
        async with session_scope() as session:
            project = Project(id=1, slug="registered", topic="test", status=ProjectStatus.planning,
                              auto_mode=False, meta={})
            session.add(project)
            await session.commit()
            await pipeline.advance_project(session, project)
            assert step_cancel.is_advance_active(1)
            assert step_cancel.active_advance_count() == 1
    finally:
        step_cancel.unregister_advance_task(1, current)


async def test_runtime_busy_counts_manual_steps_outside_queue(monkeypatch):
    from app.services import step_cancel
    from app.web.routers.runtime_streams import get_runtime_streams

    monkeypatch.setattr(step_cancel, "_advance_tasks", {})
    current = asyncio.current_task()
    step_cancel.register_advance_task(99, current)
    try:
        assert (await get_runtime_streams())["worker_busy"] == 1
    finally:
        step_cancel.unregister_advance_task(99, current)
