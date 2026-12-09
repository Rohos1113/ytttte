"""Проверка картинок монтажа: эндпоинты /montage-board/check* (§9 контракта).

Ручки зовутся напрямую (без сервера). Vision-вызов и фон-джоба подменены:
ни одного платного вызова и ни одной реальной генерации.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, Project
from app.services import db_v2
from app.web.routers import project_ops

PROJECT_ID = 77


@pytest.fixture
async def session(tmp_path: Path) -> AsyncSession:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'check_api.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await db_v2.migrate_db_v2_schema(conn)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


@pytest.fixture
async def project(session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    data_root = tmp_path / "data"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("app.settings.settings.data_dir", str(data_root))
    p = Project(id=PROJECT_ID, slug="check-api", topic="t", hero_mode="auto")
    session.add(p)
    await session.commit()
    return p


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    seen: list[dict] = []

    async def fake_publish(project_id: int, **kwargs) -> None:  # noqa: ANN003
        seen.append({"project_id": project_id, **kwargs})

    monkeypatch.setattr(project_ops, "publish_project_event", fake_publish)
    return seen


def test_check_routes_are_on_router() -> None:
    paths = {getattr(route, "path", "") for route in project_ops.router.routes}
    for suffix in ("check", "check/status", "check/run", "check/settings", "check/apply-image", "check/cancel"):
        assert f"/projects/{{project_id}}/montage-board/{suffix}" in paths, suffix


@pytest.mark.asyncio
async def test_get_check_returns_defaults(
    session: AsyncSession, project: Project, events: list[dict]
) -> None:
    out = await project_ops.montage_board_check(PROJECT_ID, session)

    assert out["settings"]["kind"] == "images"
    assert out["settings"]["mode"] == "notify"
    assert out["settings"]["max_rechecks"] == 1
    assert isinstance(out["agents"], list)
    assert out["job"]["status"] == "idle"
    assert out["frames"] == []
    assert out["history"] == []
    assert out["summary"] == {
        "total": 0,
        "pass": 0,
        "fail": 0,
        "skip": 0,
        "wait": 0,
        "regenerated": 0,
    }
    # Итог последнего прогона отдаём отдельно: пусто, пока прогонов не было.
    assert out["last_run"] is None


@pytest.mark.asyncio
async def test_get_check_frames_sorted_by_number(
    session: AsyncSession, project: Project, events: list[dict]
) -> None:
    from app.services.montage_check_meta import write_results

    write_results(
        project,
        {
            "10": {"verdict": "fail", "score": 0.2, "prompt_match": False, "problems": ["двое"]},
            "2": {"verdict": "pass", "score": 0.9, "prompt_match": True, "problems": []},
        },
    )
    await session.commit()

    out = await project_ops.montage_board_check(PROJECT_ID, session)
    assert [f["frame_number"] for f in out["frames"]] == [2, 10]
    assert out["summary"] == {
        "total": 2,
        "pass": 1,
        "fail": 1,
        "skip": 0,
        "wait": 0,
        "regenerated": 0,
    }


@pytest.mark.asyncio
async def test_get_check_status_form(session: AsyncSession, project: Project, events: list[dict]) -> None:
    from app.services.montage_check_meta import write_job

    write_job(
        project,
        {
            "status": "done",
            "phase": "done",
            "phase_detail": "готово: 1 листов",
            "done": 1,
            "total": 1,
            "result": {"total": 4, "pass": 3, "fail": 1, "skip": 0},
        },
    )
    await session.commit()

    out = await project_ops.montage_board_check_status(PROJECT_ID, session)
    assert out["job"]["status"] == "done"
    assert out["job"]["phase_detail"] == "готово: 1 листов"
    assert out["job"]["result"]["fail"] == 1


@pytest.mark.asyncio
async def test_get_check_history_items_have_url(
    session: AsyncSession, project: Project, events: list[dict]
) -> None:
    from app.services.montage_check_meta import append_history

    scenes = Path(project.data_dir) / "scenes"
    scenes.mkdir(parents=True, exist_ok=True)
    version = scenes / "frame_002_12345678.png"
    version.write_bytes(b"png")
    append_history(
        project,
        [
            {
                "frame_number": 2,
                "file": version.name,
                "path": str(version),
                "source": "generated",
                "verdict": "pass",
                "active": True,
            }
        ],
    )
    await session.commit()

    out = await project_ops.montage_board_check(PROJECT_ID, session)
    assert out["history"][0]["frame_number"] == 2
    assert out["history"][0]["url"].startswith("/api/files?path=")
    assert "frame_002_12345678.png" in out["history"][0]["url"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch",
    [
        {"kind": "nonsense"},
        {"mode": "sometimes"},
        {"unknown_field": 1},
    ],
)
async def test_post_settings_rejects_garbage(
    session: AsyncSession, project: Project, patch: dict
) -> None:
    with pytest.raises(HTTPException) as exc:
        await project_ops.montage_board_check_settings(PROJECT_ID, patch, session)
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_post_settings_patch_persists(session: AsyncSession, project: Project) -> None:
    out = await project_ops.montage_board_check_settings(
        PROJECT_ID, {"mode": "auto", "max_regens": 3}, session
    )
    assert out["settings"]["mode"] == "auto"
    assert out["settings"]["max_regens"] == 3

    session.expire_all()
    saved = await project_ops.montage_board_check(PROJECT_ID, session)
    assert saved["settings"]["mode"] == "auto"
    assert saved["settings"]["max_regens"] == 3


@pytest.mark.asyncio
async def test_run_video_kind_is_400(session: AsyncSession, project: Project) -> None:
    with pytest.raises(HTTPException) as exc:
        await project_ops.montage_board_check_run(
            PROJECT_ID, project_ops.MontageCheckRunBody(kind="video"), session
        )
    assert exc.value.status_code == 400
    assert "видео" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_run_spawns_job(
    session: AsyncSession,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []

    def fake_spawn(project_id: int, *, frame_numbers=None, scene=None, check_only=False):  # noqa: ANN001
        calls.append(
            {
                "project_id": project_id,
                "frame_numbers": frame_numbers,
                "scene": scene,
                "check_only": check_only,
            }
        )
        return None

    monkeypatch.setattr("app.services.montage_check_job.spawn_image_check_job", fake_spawn)

    out = await project_ops.montage_board_check_run(
        PROJECT_ID,
        project_ops.MontageCheckRunBody(frame_numbers=[2, 3], scene=None, check_only=True),
        session,
    )
    assert out["started"] is True
    assert out["job"]["status"] == "running"
    assert out["job"]["frame_numbers"] == [2, 3]
    assert out["job"]["check_only"] is True
    assert calls == [
        {
            "project_id": PROJECT_ID,
            "frame_numbers": [2, 3],
            "scene": None,
            "check_only": True,
        }
    ]


@pytest.mark.asyncio
async def test_run_while_running_returns_already_running(
    session: AsyncSession,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import montage_check_job

    async def _slow() -> None:
        await asyncio.sleep(30)

    task = asyncio.create_task(_slow())
    montage_check_job._tasks[PROJECT_ID] = task
    try:
        out = await project_ops.montage_board_check_run(PROJECT_ID, None, session)
    finally:
        task.cancel()
        montage_check_job._tasks.pop(PROJECT_ID, None)
        with pytest.raises(asyncio.CancelledError):
            await task

    assert out["started"] is False
    assert out["already_running"] is True
    assert out["job"]["status"] == "running"


@pytest.mark.asyncio
async def test_apply_image_unknown_file_is_400(session: AsyncSession, project: Project) -> None:
    body = project_ops.MontageCheckApplyImageBody(frame_number=1, file="frame_001_deadbeef.png")
    with pytest.raises(HTTPException) as exc:
        await project_ops.montage_board_check_apply_image(PROJECT_ID, body, session)
    assert exc.value.status_code == 400
    assert "не найден" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_apply_image_rejects_foreign_path(session: AsyncSession, project: Project) -> None:
    body = project_ops.MontageCheckApplyImageBody(frame_number=1, file="../evil.png")
    with pytest.raises(HTTPException) as exc:
        await project_ops.montage_board_check_apply_image(PROJECT_ID, body, session)
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_apply_image_current_version_ok(session: AsyncSession, project: Project) -> None:
    scenes = Path(project.data_dir) / "scenes"
    scenes.mkdir(parents=True, exist_ok=True)
    current = scenes / "frame_001_abcdef12.png"
    current.write_bytes(b"png")

    body = project_ops.MontageCheckApplyImageBody(frame_number=1, file=current.name)
    out = await project_ops.montage_board_check_apply_image(PROJECT_ID, body, session)
    assert out["ok"] is True
    assert out["frame_number"] == 1
    assert out["image_url"].startswith("/api/files?path=")
    assert "frame_001_abcdef12.png" in out["image_url"]


@pytest.mark.asyncio
async def test_cancel_when_nothing_runs(session: AsyncSession, project: Project) -> None:
    out = await project_ops.montage_board_check_cancel(PROJECT_ID, session)
    assert out == {"cancelled": False}


def test_image_check_job_key_is_reconciled() -> None:
    from app.services.montage_board_job_state import _JOB_KEYS

    assert "image_check_job" in _JOB_KEYS


def test_get_image_check_job_reads_meta(project: Project) -> None:
    from app.services.montage_check_job import get_image_check_job
    from app.services.montage_check_meta import write_job

    assert get_image_check_job(project)["status"] == "idle"
    write_job(project, {"status": "done", "result": {"total": 4}})
    assert get_image_check_job(project)["status"] == "done"


@pytest.mark.asyncio
async def test_spawn_and_cancel_image_check_job(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import montage_check_job

    published: list[dict] = []
    started = asyncio.Event()

    async def fake_publish(project_id: int, **kwargs) -> None:  # noqa: ANN003
        published.append({"project_id": project_id, **kwargs})

    async def fake_run(  # noqa: ANN001
        project_id: int, *, frame_numbers=None, scene=None, check_only=False
    ) -> dict:
        started.set()
        await asyncio.sleep(30)
        return {"cancelled": False, "error": None}

    monkeypatch.setattr(montage_check_job, "publish_project_event", fake_publish)
    monkeypatch.setattr("app.services.montage_check_images.run_image_check", fake_run)

    task = montage_check_job.spawn_image_check_job(4242, frame_numbers=[1, 2])
    try:
        # Второй спавн не плодит задач.
        assert montage_check_job.spawn_image_check_job(4242) is task
        assert montage_check_job.is_image_check_job_live(4242) is True
        await asyncio.wait_for(started.wait(), 5)
        assert await montage_check_job.cancel_image_check_job(4242) is True
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        montage_check_job._tasks.pop(4242, None)

    assert montage_check_job.is_image_check_job_live(4242) is False
    assert [e["payload"]["status"] for e in published] == ["running", "cancelled"]
    assert published[-1]["payload"]["refresh_board"] is True
