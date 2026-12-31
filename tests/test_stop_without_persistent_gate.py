"""STOP cancels current work without a persistent user-stop gate or cascade."""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.settings as app_settings
from app.models import Base, Project, ProjectStatus
from app.services.project_control import _set_user_stop_gate, stop_project_running
from app.services.sidebar_layout import get_gen_queue, is_gen_queue_halted, set_gen_queue
from app.services.step_cancel import (
    clear_stop,
    is_stop_requested,
    register_advance_task,
    unregister_advance_task,
)


@pytest.fixture
async def session(tmp_path, monkeypatch) -> AsyncSession:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(app_settings.settings, "data_dir", data_dir)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as s:
            yield s
    finally:
        await engine.dispose()


def assert_no_stop_gates(project: Project) -> None:
    meta = project.meta or {}
    assert "user_stop" not in meta
    assert "mass_lane_user_stop" not in meta
    assert "auto_await_manual_start" not in meta


@pytest.mark.asyncio
async def test_stop_cancels_running_task_and_preserves_other_projects(session):
    parent = Project(
        slug="parent", topic="Parent", status=ProjectStatus.new, auto_mode=True, meta={"mass_factory": True}
    )
    session.add(parent)
    await session.flush()
    current = Project(
        slug="current",
        topic="Current",
        status=ProjectStatus.planning,
        auto_mode=True,
        meta={"mass_parent_id": parent.id},
    )
    peer = Project(
        slug="peer",
        topic="Peer",
        status=ProjectStatus.new,
        auto_mode=True,
        meta={"mass_parent_id": parent.id},
    )
    session.add_all([current, peer])
    await session.flush()
    set_gen_queue([current.id, peer.id])

    task = asyncio.create_task(asyncio.Event().wait())
    register_advance_task(current.id, task)
    try:
        info = await stop_project_running(session, current)
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert task.cancelled()
        assert info["ok"] is True
        assert info["stopped_kind"] == "running"
        assert current.status is ProjectStatus.new
        assert current.auto_mode is False
        assert_no_stop_gates(current)
        assert get_gen_queue() == [peer.id]
        assert is_gen_queue_halted() is False
        await session.refresh(peer)
        await session.refresh(parent)
        assert peer.auto_mode is True
        assert parent.auto_mode is True
        assert_no_stop_gates(peer)
        assert_no_stop_gates(parent)
        assert not (parent.meta or {}).get("mass_family_halted")
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        unregister_advance_task(current.id, task)
        clear_stop(current.id)


@pytest.mark.asyncio
async def test_compat_stop_helper_clears_legacy_flags_and_only_dequeues_current(session):
    project = Project(
        slug="legacy",
        topic="Legacy",
        status=ProjectStatus.script_ready,
        auto_mode=True,
        meta={
            "user_stop": True,
            "mass_lane_user_stop": True,
            "auto_await_manual_start": True,
            "keep": "value",
        },
    )
    session.add(project)
    await session.flush()
    set_gen_queue([project.id, 999])

    _set_user_stop_gate(project)
    await session.flush()
    await session.refresh(project)

    assert project.auto_mode is False
    assert_no_stop_gates(project)
    assert project.meta["keep"] == "value"
    assert get_gen_queue() == [999]
    assert is_gen_queue_halted() is False


@pytest.mark.asyncio
async def test_ready_stop_leaves_no_cancellation_file_or_persistent_gate(session):
    project = Project(slug="ready", topic="Ready", status=ProjectStatus.script_ready, auto_mode=True)
    session.add(project)
    await session.flush()
    set_gen_queue([project.id])
    try:
        info = await stop_project_running(session, project)
        assert info["ok"] is True
        assert project.status is ProjectStatus.script_ready
        assert project.auto_mode is False
        assert_no_stop_gates(project)
        assert not is_stop_requested(project.id)
        assert get_gen_queue() == []
        assert is_gen_queue_halted() is False
    finally:
        clear_stop(project.id)
