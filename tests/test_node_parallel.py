"""Параллельный запуск любых нод: сколько разрешено слотов — столько и идёт.

Проверяется главное обещание: N одновременных нод, независимо от того, в одном
они проекте или в разных, и независимо от типа ноды (картинки, видео, «кино по
плану»). Плюс то, что параллельность не ломает состояние проекта: статус
возвращается живой соседней ноде, ошибка одной ноды не трогает другую, отмена
точечная.
"""

from __future__ import annotations

import asyncio

import pytest

from app.models import Project, ProjectStatus


async def _add_project(pid: int) -> None:
    from app.db import session_scope

    async with session_scope() as session:
        session.add(
            Project(
                id=pid,
                slug=f"node-par-{pid}",
                topic="test",
                status=ProjectStatus.enrich_1_ready,
                auto_mode=False,
                meta={},
            )
        )


async def _noop(*_args, **_kwargs) -> None:
    return None


@pytest.fixture(autouse=True)
def _clean_jobs():
    from app.services import node_jobs

    node_jobs.clear_all()
    yield
    node_jobs.clear_all()


async def _wait_started(started: dict[str, asyncio.Event], key: str, timeout: float = 10.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        event = started.get(key)
        if event is not None:
            remaining = max(0.01, deadline - asyncio.get_running_loop().time())
            await asyncio.wait_for(event.wait(), remaining)
            return event
        await asyncio.sleep(0.01)
    raise AssertionError(f"нода {key} не дошла до обработчика за {timeout}s")


async def test_two_nodes_of_one_project_run_at_the_same_time(monkeypatch):
    from app.services import node_jobs
    from app.services.plan_cinema import nodes as pknodes

    await _add_project(1)
    monkeypatch.setattr("app.services.run_sync.prepare_node_for_step_start", _noop)

    started: dict[str, asyncio.Event] = {}
    gates: dict[str, asyncio.Event] = {}
    live: set[str] = set()
    peak = 0

    async def fake_run(_session, _project, *, node_key, slot_idx):
        started.setdefault(node_key, asyncio.Event())
        gate = gates.setdefault(node_key, asyncio.Event())
        live.add(node_key)
        nonlocal peak
        peak = max(peak, len(live))
        started[node_key].set()
        try:
            await gate.wait()
        finally:
            live.discard(node_key)

    monkeypatch.setattr(pknodes, "run_plan_cinema_node", fake_run)
    monkeypatch.setattr("app.services.gen_queue.worker_max_parallel", lambda: 2)

    a = node_jobs.spawn_excel_node_job(1, "n_excel_gpt_pk_scenes")
    b = node_jobs.spawn_excel_node_job(1, "n_excel_gpt_pk_cast")
    try:
        await _wait_started(started, "n_excel_gpt_pk_scenes")
        await _wait_started(started, "n_excel_gpt_pk_cast")
        assert live == {"n_excel_gpt_pk_scenes", "n_excel_gpt_pk_cast"}
        assert node_jobs.active_node_jobs() == 2
    finally:
        for gate in gates.values():
            gate.set()
        await asyncio.gather(a, b, return_exceptions=True)
    assert peak == 2
    assert node_jobs.active_node_jobs() == 0


async def test_media_node_runs_parallel_with_excel_node(monkeypatch):
    """«Картинки» и нода доработки одного проекта идут одновременно."""
    from app.orchestrator.steps import generate_images
    from app.services import node_jobs
    from app.services.plan_cinema import nodes as pknodes

    await _add_project(2)
    monkeypatch.setattr("app.services.run_sync.prepare_node_for_step_start", _noop)
    monkeypatch.setattr("app.services.run_sync.complete_active_node_for_step", _noop)
    monkeypatch.setattr("app.services.step_billing.step_billing", lambda *a, **k: _nullctx())
    monkeypatch.setattr("app.services.gen_queue.worker_max_parallel", lambda: 4)

    started: dict[str, asyncio.Event] = {}
    gates: dict[str, asyncio.Event] = {}
    live: set[str] = set()

    async def fake_media(_session, _project, _bot=None):
        key = "img"
        started.setdefault(key, asyncio.Event())
        gates.setdefault(key, asyncio.Event())
        live.add(key)
        started[key].set()
        try:
            await gates[key].wait()
        finally:
            live.discard(key)

    async def fake_pk(_session, _project, *, node_key, slot_idx):
        started.setdefault(node_key, asyncio.Event())
        gates.setdefault(node_key, asyncio.Event())
        live.add(node_key)
        started[node_key].set()
        try:
            await gates[node_key].wait()
        finally:
            live.discard(node_key)

    monkeypatch.setattr(generate_images, "run", fake_media)
    monkeypatch.setattr(pknodes, "run_plan_cinema_node", fake_pk)

    a = node_jobs.spawn_step_node_job(2, "img", "n_images_2")
    b = node_jobs.spawn_excel_node_job(2, "n_excel_gpt_pk_shots")
    try:
        await _wait_started(started, "img")
        await _wait_started(started, "n_excel_gpt_pk_shots")
        assert live == {"img", "n_excel_gpt_pk_shots"}
        assert node_jobs.active_node_jobs() == 2
    finally:
        for gate in gates.values():
            gate.set()
        await asyncio.gather(a, b, return_exceptions=True)


async def test_finished_node_returns_status_to_live_sibling(monkeypatch):
    """Ушла одна нода — проект остаётся в статусе той, что ещё работает."""
    from app.orchestrator.steps import generate_images
    from app.services import node_jobs

    await _add_project(3)
    monkeypatch.setattr("app.services.run_sync.prepare_node_for_step_start", _noop)
    monkeypatch.setattr("app.services.run_sync.complete_active_node_for_step", _noop)
    monkeypatch.setattr("app.services.step_billing.step_billing", lambda *a, **k: _nullctx())

    media_gate = asyncio.Event()
    media_started = asyncio.Event()

    async def fake_media(_session, _project, _bot=None):
        media_started.set()
        await media_gate.wait()

    monkeypatch.setattr(generate_images, "run", fake_media)
    task = node_jobs.spawn_step_node_job(3, "img", "n_images_2")
    try:
        await asyncio.wait_for(media_started.wait(), 10)
        # Пока нода жива — она владеет статусом шага.
        node_jobs._PROJECT_ACTIVE.setdefault(3, {})["other"] = ProjectStatus.generating_videos
        media_gate.set()
        await asyncio.wait_for(task, 10)
        from app.db import session_scope

        async with session_scope() as session:
            project = await session.get(Project, 3)
            # Статус соседа сохранён, а не затёрт «картинки готовы».
            assert project.status is ProjectStatus.generating_videos
    finally:
        media_gate.set()
        node_jobs._PROJECT_ACTIVE.clear()


def _nullctx():
    class _Ctx:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_exc):
            return False

    return _Ctx()


async def test_node_slots_share_budget_with_project_advances(monkeypatch):
    from app.services import node_jobs

    monkeypatch.setattr("app.services.gen_queue.worker_max_parallel", lambda: 2)
    monkeypatch.setattr("app.services.step_cancel.active_advance_count", lambda: 1)
    assert node_jobs.node_slots_free() == 1


async def test_cancel_one_node_keeps_sibling_alive(monkeypatch):
    from app.services import node_jobs
    from app.services.plan_cinema import nodes as pknodes

    await _add_project(4)
    monkeypatch.setattr("app.services.run_sync.prepare_node_for_step_start", _noop)
    gates: dict[str, asyncio.Event] = {}
    ready: set[str] = set()
    cancelled: set[str] = set()

    async def fake_run(_session, _project, *, node_key, slot_idx):
        gate = gates.setdefault(node_key, asyncio.Event())
        ready.add(node_key)
        try:
            await gate.wait()
        except asyncio.CancelledError:
            cancelled.add(node_key)
            raise

    monkeypatch.setattr(pknodes, "run_plan_cinema_node", fake_run)
    a = node_jobs.spawn_excel_node_job(4, "n_excel_gpt_pk_qc")
    b = node_jobs.spawn_excel_node_job(4, "n_excel_gpt_pk_fix")
    try:
        deadline = asyncio.get_running_loop().time() + 10
        while len(ready) < 2 and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)
        assert ready == {"n_excel_gpt_pk_qc", "n_excel_gpt_pk_fix"}
        assert node_jobs.cancel_node_job(4, "n_excel_gpt_pk_qc") is True
        await asyncio.gather(a, return_exceptions=True)
        assert "n_excel_gpt_pk_qc" in cancelled
        assert node_jobs.is_node_job_live(4, "n_excel_gpt_pk_fix")
    finally:
        gates.setdefault("n_excel_gpt_pk_fix", asyncio.Event()).set()
        await asyncio.gather(a, b, return_exceptions=True)
    assert node_jobs.is_node_job_live(4, "n_excel_gpt_pk_fix") is False


async def test_project_stop_cancels_parallel_nodes():
    from app.services import node_jobs

    task = asyncio.create_task(asyncio.sleep(3600))
    node_jobs._JOBS[(9, "n_excel_gpt_pk_scenes")] = task
    node_jobs._JOBS[(9, "n_images_2")] = asyncio.create_task(asyncio.sleep(3600))
    try:
        stopped = node_jobs.cancel_project_node_jobs(9)
        assert sorted(stopped) == ["n_excel_gpt_pk_scenes", "n_images_2"]
    finally:
        await asyncio.gather(*node_jobs._JOBS.values(), return_exceptions=True)
        node_jobs._JOBS.clear()


async def test_worker_skips_step_owned_by_parallel_node(monkeypatch):
    """One click = one step handler: advance must not run a live node's step again."""
    from types import SimpleNamespace

    from app.orchestrator import pipeline
    from app.orchestrator.steps import generate_images
    from app.services import node_jobs

    await _add_project(8)
    monkeypatch.setattr("app.services.run_sync.prepare_node_for_step_start", _noop)
    monkeypatch.setattr("app.services.run_sync.complete_active_node_for_step", _noop)
    monkeypatch.setattr("app.services.step_billing.step_billing", lambda *a, **k: _nullctx())
    monkeypatch.setattr("app.services.gen_queue.worker_max_parallel", lambda: 4)

    started: dict[str, asyncio.Event] = {}
    gate = asyncio.Event()
    calls: list[int] = []

    async def fake_media(_session, _project, _bot=None):
        calls.append(1)
        started["img"] = asyncio.Event()
        started["img"].set()
        await gate.wait()

    monkeypatch.setattr(generate_images, "run", fake_media)
    task = node_jobs.spawn_step_node_job(8, "img", "n_images_2")
    try:
        await _wait_started(started, "img")
        assert node_jobs.live_step_owner(8, ProjectStatus.generating_images) == "n_images_2"
        await pipeline.advance_project(
            SimpleNamespace(),
            SimpleNamespace(id=8, status=ProjectStatus.generating_images, meta={}),
            None,
        )
        assert len(calls) == 1
    finally:
        gate.set()
        await task
    assert node_jobs.live_step_owner(8, ProjectStatus.generating_images) is None


async def test_excel_node_rerun_clears_old_completed_key(monkeypatch):
    """A new parallel prompt run must not be healed to done by its old key."""
    from app.db import session_scope
    from app.services import node_jobs
    from app.services.plan_cinema import nodes as pknodes

    await _add_project(9)
    async with session_scope() as session:
        project = await session.get(Project, 9)
        project.meta = {"excel_gpt_completed_keys": ["n_prompts"]}
        await session.commit()
    monkeypatch.setattr("app.services.run_sync.prepare_node_for_step_start", _noop)
    seen: list[str] = []

    async def fake_run(_session, _project, *, node_key, slot_idx):
        seen.append(node_key)

    monkeypatch.setattr(pknodes, "run_plan_cinema_node", fake_run)
    await node_jobs.spawn_excel_node_job(9, "n_prompts")
    async with session_scope() as session:
        project = await session.get(Project, 9)
        keys = [str(k) for k in (project.meta or {}).get("excel_gpt_completed_keys", [])]
    assert seen == ["n_prompts"]
    assert "n_prompts" not in keys


async def test_supported_parallel_steps_cover_media():
    from app.services import node_jobs

    assert node_jobs.supports_parallel_step("img")
    assert node_jobs.supports_parallel_step("video")
    assert not node_jobs.supports_parallel_step("excel_gpt")


async def test_meta_lock_is_per_project_and_serializes_merge():
    from app.services.node_jobs import project_meta_lock

    assert project_meta_lock(1) is project_meta_lock(1)
    assert project_meta_lock(1) is not project_meta_lock(2)

    meta: dict[str, list[str]] = {"excel_gpt_completed_keys": []}

    async def finish(key: str) -> None:
        async with project_meta_lock(5):
            current = list(meta["excel_gpt_completed_keys"])
            await asyncio.sleep(0)
            if key not in current:
                current.append(key)
            meta["excel_gpt_completed_keys"] = current

    await asyncio.gather(finish("n_excel_gpt_pk_scenes"), finish("n_excel_gpt_pk_cast"))
    assert sorted(meta["excel_gpt_completed_keys"]) == [
        "n_excel_gpt_pk_cast",
        "n_excel_gpt_pk_scenes",
    ]
