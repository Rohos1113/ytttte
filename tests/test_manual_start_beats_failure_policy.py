"""Ручной старт побеждает политику падений, авто-режим — нет.

Правило владельца: если человек нажал «Запустить» у любой ноды, она обязана
стартовать — ни sleep 30 мин, ни исчерпанные ретраи не блокируют. Авто-режим
(воркер, auto_advance, очередь, auto-resume после сна) политику уважает.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Project, ProjectStatus
from app.services.manual_start import (
    MANUAL_START_AT_KEY,
    MANUAL_STARTS_KEY,
    release_failure_policy_hold,
)
from app.services.project_control import resume_project
from app.services.project_steps import start_step
from app.services.step_failure_policy import is_sleeping, maybe_resume_after_sleep

FUTURE = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()


def _paused_project(slug: str) -> Project:
    """Как живой #4: paused, сон 30 мин и исчерпанные ретраи по фонам."""
    return Project(
        slug=slug,
        topic="t",
        status=ProjectStatus.paused,
        general_plan="x" * 200,
        meta={
            "paused_from_status": ProjectStatus.generating_backgrounds.value,
            "step_failure": {
                "sleep_until": FUTURE,
                "abandoned_at": "2026-11-25T11:37:54+00:00",
                "recovery_cycles": 3,
                "last_running": ProjectStatus.generating_backgrounds.value,
                "total_fails": {
                    ProjectStatus.generating_backgrounds.value: 3,
                    ProjectStatus.generating_hero.value: 7,
                },
            },
        },
    )


@pytest.fixture
async def session(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    from app import settings as app_settings

    monkeypatch.setattr(app_settings.settings, "data_dir", tmp_path / "data")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


def test_helper_clears_sleep_and_exhaustion_keeps_other_counters() -> None:
    p = _paused_project("helper")
    cleared = release_failure_policy_hold(
        p, running_key=ProjectStatus.generating_backgrounds.value
    )
    fs = p.meta["step_failure"]
    assert "failure_sleep" in cleared
    assert "failure_exhausted" in cleared
    assert "sleep_until" not in fs
    assert "abandoned_at" not in fs
    assert "recovery_cycles" not in fs
    # Счётчик запускаемого шага начинает новый отсчёт, чужие остаются (статистика).
    assert ProjectStatus.generating_backgrounds.value not in fs["total_fails"]
    assert fs["total_fails"][ProjectStatus.generating_hero.value] == 7
    # Прежнее значение счётчика запущенного шага сохранено как статистика.
    assert fs["manual_start_reset_counts"][ProjectStatus.generating_backgrounds.value] == 3
    assert fs[MANUAL_START_AT_KEY]
    assert fs[MANUAL_STARTS_KEY] == 1


def test_helper_reports_nothing_when_nothing_blocks() -> None:
    p = Project(slug="clean", topic="t", status=ProjectStatus.new, meta={})
    assert release_failure_policy_hold(p, running_key="planning") == []


@pytest.mark.asyncio
async def test_manual_start_when_paused_starts_node(session) -> None:
    """▶ ноды при paused + сон + исчерпанные ретраи — нода стартует."""
    p = _paused_project("manual-bg")
    session.add(p)
    await session.flush()
    p.data_dir.mkdir(parents=True, exist_ok=True)

    status = await start_step(session, p, "bg", explicit_ui_start=True)

    assert status is ProjectStatus.generating_backgrounds
    assert p.status is ProjectStatus.generating_backgrounds
    assert not is_sleeping(p)
    fs = p.meta["step_failure"]
    assert "sleep_until" not in fs
    assert "abandoned_at" not in fs
    assert ProjectStatus.generating_backgrounds.value not in (fs.get("total_fails") or {})


@pytest.mark.asyncio
async def test_manual_resume_clears_sleep(session) -> None:
    """«Продолжить»/снять паузу — тоже ручной старт: сон и исчерпание снимаются."""
    p = _paused_project("manual-resume")
    session.add(p)
    await session.flush()

    status = await resume_project(session, p)

    assert status == ProjectStatus.generating_backgrounds.value
    assert not is_sleeping(p)
    assert "abandoned_at" not in p.meta["step_failure"]
    # Счётчик шага, куда проект вернулся, обнулён: следующий сбой не «добьёт» сразу.
    assert ProjectStatus.generating_backgrounds.value not in p.meta["step_failure"]["total_fails"]


@pytest.mark.asyncio
async def test_auto_resume_after_sleep_respects_policy(session) -> None:
    """Авто-ветка при тех же условиях не стартует: сон в силе, статус paused."""
    p = _paused_project("auto-sleep")
    session.add(p)
    await session.flush()

    assert is_sleeping(p)
    assert await maybe_resume_after_sleep(session, p) is False
    assert p.status is ProjectStatus.paused
    assert is_sleeping(p)


@pytest.mark.asyncio
async def test_auto_continue_keeps_sleep(session) -> None:
    """«Продолжить» от задачи чата (by_human=False) политику падений уважает."""
    from app.orchestrator.auto_advance import continue_project_pipeline

    p = _paused_project("auto-continue")
    session.add(p)
    await session.flush()

    info = await continue_project_pipeline(session, p, by_human=False)

    assert info["action"] == "resumed"
    assert p.status is ProjectStatus.generating_backgrounds
    assert is_sleeping(p), "сон после ошибок авто-ветка снимать не должна"


@pytest.mark.asyncio
async def test_non_manual_start_keeps_exhaustion_marker(session) -> None:
    """Старт не от человека (очередь/агент) исчерпанные ретраи не снимает."""
    p = _paused_project("auto-start")
    session.add(p)
    await session.flush()
    p.data_dir.mkdir(parents=True, exist_ok=True)

    status = await start_step(session, p, "bg", skip_queue_guard=True)

    assert status is ProjectStatus.generating_backgrounds
    fs = p.meta["step_failure"]
    assert fs.get("abandoned_at"), "авто-старт не снимает исчерпание ретраев"
    assert "sleep_until" not in fs


def test_managed_launch_does_not_refuse_paused_sleeping_project() -> None:
    """Панель управляемого запуска — ручной вход: сон/исчерпание не отказ."""
    from app.services.managed_launch import require_idle_project

    p = _paused_project("managed")
    p.id = 77
    require_idle_project(p)  # не бросает: сон снимает вызывающий, а не отказ

    stopped = _paused_project("managed-stop")
    stopped.id = 78
    stopped.meta = {**stopped.meta, "user_stop": True}
    with pytest.raises(ValueError, match="user_stop"):
        require_idle_project(stopped)
