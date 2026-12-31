from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import FrameStatus, ProjectStatus
from app.services.plan_cinema import image_prompts_v2_images as images
from app.services.plan_cinema import shots_render


def _frame(status="ready"):
    return SimpleNamespace(
        status=FrameStatus.image_prompt_ready,
        attrs={
            "кадры": [
                {"id": "S1-K1", "промт_картинки": "legacy projection", "image_prompt": {"status": status}}
            ]
        },
    )


def _pair_frame():
    return SimpleNamespace(
        status=FrameStatus.image_prompt_ready,
        attrs={
            "кадры": [
                {
                    "id": "S1-K1",
                    "image_prompt": {
                        "status": "ready",
                        "start": {"prompt": "START"},
                        "end": {"prompt": "END"},
                    },
                }
            ]
        },
    )


def test_mixed_contracts_cannot_fall_back_to_legacy():
    frame = _frame()
    assert images.v2_project([frame])
    frame.attrs["кадры"].append({"id": "S1-K2", "промт_картинки": "old"})
    with pytest.raises(RuntimeError, match="Смешаны"):
        images.v2_project([frame])


@pytest.mark.asyncio
async def test_blocked_v2_never_calls_render(monkeypatch):
    render = AsyncMock()
    monkeypatch.setattr(shots_render, "render_v2_ordered", render)
    with pytest.raises(RuntimeError, match="заблокированы"):
        await images.render_v2_project(None, SimpleNamespace(), [_frame("blocked")])
    render.assert_not_awaited()


@pytest.mark.asyncio
async def test_refusal_never_falls_back_to_scene_queue(monkeypatch, tmp_path):
    project = SimpleNamespace(
        id=4,
        status=ProjectStatus.generating_images,
        meta={"shot_render_failures": {"codes": ["S1-K1"], "errors": {"S1-K1": "stale refs"}, "at": "now"}},
        data_dir=tmp_path,
    )
    path = shots_render.shot_path(project, "S1-K1")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"old image must not satisfy ready")
    session = SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(shots_render, "render_v2_ordered", AsyncMock(return_value=(0, 0)))
    with pytest.raises(RuntimeError, match="legacy очередь запрещена"):
        await images.render_v2_project(session, project, [_frame()])


@pytest.mark.asyncio
async def test_pair_requires_generated_end_file(monkeypatch, tmp_path):
    project = SimpleNamespace(id=4, status=ProjectStatus.generating_images, meta={}, data_dir=tmp_path)
    path = shots_render.shot_path(project, "S1-K1")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"start image")
    session = SimpleNamespace(commit=AsyncMock(), refresh=AsyncMock(), flush=AsyncMock())
    ordered_render = AsyncMock(return_value=(0, 0))
    monkeypatch.setattr(shots_render, "render_v2_ordered", ordered_render)
    with pytest.raises(RuntimeError, match="S1-K1-END"):
        await images.render_v2_project(session, project, [_pair_frame()])
    ordered_render.assert_awaited_once()


@pytest.mark.asyncio
async def test_pair_finishes_only_with_both_start_and_end_files(monkeypatch, tmp_path):
    project = SimpleNamespace(id=4, status=ProjectStatus.generating_images, meta={}, data_dir=tmp_path)
    for shot_id in ("S1-K1", shots_render.end_shot_id("S1-K1")):
        path = shots_render.shot_path(project, shot_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"accepted image")
    session = SimpleNamespace(commit=AsyncMock(), refresh=AsyncMock(), flush=AsyncMock())
    ordered_render = AsyncMock(return_value=(0, 0))
    monkeypatch.setattr(shots_render, "render_v2_ordered", ordered_render)
    await images.render_v2_project(session, project, [_pair_frame()])
    assert project.status is ProjectStatus.images_ready
    ordered_render.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_images_v2_never_starts_animation_sidecar(monkeypatch):
    from app.orchestrator.steps import generate_images
    from app.services import anim_pr_sidecar, artifact_recovery

    sidecar = AsyncMock()
    monkeypatch.setattr(anim_pr_sidecar, "ensure_anim_pr_sidecar", sidecar)
    monkeypatch.setattr(artifact_recovery, "recover_scene_images_from_disk", AsyncMock(return_value=[]))
    render = AsyncMock()
    monkeypatch.setattr(images, "render_v2_project", render)
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [_frame()]))
    session = SimpleNamespace(execute=AsyncMock(return_value=result))
    project = SimpleNamespace(id=4, status=ProjectStatus.generating_images)
    await generate_images.run(session, project)
    render.assert_awaited_once()
    sidecar.assert_not_called()


@pytest.mark.asyncio
async def test_v2_success_finishes_without_legacy_scene_png(monkeypatch, tmp_path):
    project = SimpleNamespace(id=4, status=ProjectStatus.generating_images, meta={}, data_dir=tmp_path)
    session = SimpleNamespace(commit=AsyncMock(), refresh=AsyncMock(), flush=AsyncMock())
    path = shots_render.shot_path(project, "S1-K1")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"accepted mocked shot")
    monkeypatch.setattr(shots_render, "render_v2_ordered", AsyncMock(return_value=(1, 0)))
    frame = _frame()
    await images.render_v2_project(session, project, [frame])
    assert project.status is ProjectStatus.images_ready
    assert frame.status is FrameStatus.image_generated
    assert not (tmp_path / "scenes").exists()
