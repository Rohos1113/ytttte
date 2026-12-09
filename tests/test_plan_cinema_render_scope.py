"""Partial own-node rendering must never touch another scene's queue/status."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.models import FrameStatus, ProjectStatus
from app.orchestrator.steps import generate_images
from app.services.plan_cinema import apply, backgrounds_render, image_prompts_v2_images, shots_render


def project(tmp_path):
    return SimpleNamespace(id=4, data_dir=tmp_path, status=ProjectStatus.generating_images,
                           meta={"plan_cinema_scene_scope": {"node_key": "n_images_2", "scene_numbers": [1],
                                                            "previous_status": ProjectStatus.enrich_1_ready.value}})


def frame(number):
    return SimpleNamespace(number=number, attrs={"кадры": [{"id": f"S{number}-K1", "image_prompt_v2": {"status": "ready"}}]},
                           status=FrameStatus.image_prompt_ready)


async def test_generate_images_selects_only_requested_scene_before_v2_or_global_recovery(monkeypatch, tmp_path):
    p = project(tmp_path)
    one, other = frame(1), frame(2)
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [one, other]))))
    render = AsyncMock()
    monkeypatch.setattr(image_prompts_v2_images, "render_v2_project", render)
    monkeypatch.setattr(generate_images, "frame_is_archived", lambda _: False)
    from app.services import artifact_recovery
    recovery = AsyncMock(side_effect=AssertionError("no global artifact recovery on partial"))
    monkeypatch.setattr(artifact_recovery, "recover_scene_images_from_disk", recovery)
    await generate_images.run(session, p)
    render.assert_awaited_once_with(session, p, [one])
    recovery.assert_not_awaited()
    assert other.status is FrameStatus.image_prompt_ready


async def test_partial_images_missing_scene_fails_before_render(monkeypatch, tmp_path):
    p = project(tmp_path)
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [frame(2)]))))
    render = AsyncMock()
    monkeypatch.setattr(image_prompts_v2_images, "render_v2_project", render)
    monkeypatch.setattr(generate_images, "frame_is_archived", lambda _: False)
    with pytest.raises(ValueError, match="отсутствуют"):
        await generate_images.run(session, p)
    render.assert_not_awaited()


async def test_partial_v2_restores_previous_status_without_marking_other_frames(monkeypatch, tmp_path):
    p = project(tmp_path)
    one, other = frame(1), frame(2)
    session = SimpleNamespace(commit=AsyncMock(), refresh=AsyncMock(), flush=AsyncMock())
    render = AsyncMock()
    monkeypatch.setattr(shots_render, "render_missing", render)
    monkeypatch.setattr(shots_render, "shot_path", lambda *_: SimpleNamespace(is_file=lambda: True))
    await image_prompts_v2_images.render_v2_project(session, p, [one])
    render.assert_awaited_once_with(session, p, [one])
    assert one.status is FrameStatus.image_generated
    assert other.status is FrameStatus.image_prompt_ready
    assert p.status is ProjectStatus.enrich_1_ready
    session.flush.assert_awaited_once()


async def test_partial_missing_previous_status_fails_before_paid_boundary(monkeypatch, tmp_path):
    p = project(tmp_path)
    p.meta["plan_cinema_scene_scope"].pop("previous_status")
    render = AsyncMock()
    monkeypatch.setattr(shots_render, "render_missing", render)
    with pytest.raises(ValueError, match="previous_status"):
        await image_prompts_v2_images.render_v2_project(SimpleNamespace(), p, [frame(1)])
    render.assert_not_awaited()


async def test_background_scope_filters_before_sheet_expansion_and_paid_boundary(monkeypatch, tmp_path):
    p = project(tmp_path)
    one = SimpleNamespace(number=1, attrs={"фон": "f01"})
    other = SimpleNamespace(number=2, attrs={"фон": "f02"})
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[one, other]))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={"f01": {"промт": "ONE"}, "f02": {"промт": "OTHER"}}))
    context = AsyncMock(return_value={})
    monkeypatch.setattr(backgrounds_render, "load_view_context", context)
    seen = []
    from app.services.plan_cinema import background_sheets

    def expand(backgrounds, **_):
        seen.append(set(backgrounds))
        return backgrounds

    monkeypatch.setattr(background_sheets, "expand_sheets", expand)
    monkeypatch.setattr(backgrounds_render, "build_background_prompt", lambda p, attrs: {"prompt": attrs["промт"], "style": ""})
    monkeypatch.setattr(backgrounds_render, "_background_media_settings", lambda _: {})
    monkeypatch.setattr(backgrounds_render, "prompt_fingerprint", lambda *_: "fingerprint")
    monkeypatch.setattr(backgrounds_render, "background_path", lambda *_: SimpleNamespace(is_file=lambda: False))
    draw = AsyncMock(return_value=tmp_path / "received.png")
    monkeypatch.setattr(backgrounds_render, "render_one", draw)
    monkeypatch.setattr(backgrounds_render, "record_artifact", AsyncMock())
    monkeypatch.setattr(backgrounds_render, "_commit_background_results", AsyncMock())
    monkeypatch.setattr(backgrounds_render, "_notify_check", Mock())
    result = await backgrounds_render.render_missing(SimpleNamespace(), p, force=True)
    assert result == (1, 0)
    assert seen == [{"f01"}]
    assert set(context.await_args.args[2]) == {"f01"}
    draw.assert_awaited_once()
    assert draw.await_args.kwargs["code"] == "f01"
    assert draw.await_args.kwargs["prompt"] == "ONE"


async def test_partial_legacy_image_queue_is_blocked_before_render(monkeypatch, tmp_path):
    p = project(tmp_path)
    one = frame(1)
    one.attrs["кадры"][0].pop("image_prompt_v2")
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [one]))))
    monkeypatch.setattr(generate_images, "frame_is_archived", lambda _: False)
    render = AsyncMock()
    monkeypatch.setattr(shots_render, "render_missing", render)
    with pytest.raises(RuntimeError, match="image_prompt_v2"):
        await generate_images.run(session, p)
    render.assert_not_awaited()


async def test_background_step_partial_restores_status_without_global_counter(monkeypatch, tmp_path):
    from app.orchestrator.steps import generate_backgrounds
    from app.services import db_v2

    p = project(tmp_path)
    p.status = ProjectStatus.generating_backgrounds
    session = SimpleNamespace(commit=AsyncMock(), execute=AsyncMock(side_effect=AssertionError("no global artifact count")))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={"f01": {"промт": "ONE"}}))
    draw = AsyncMock(return_value=(1, 0))
    monkeypatch.setattr(backgrounds_render, "render_missing", draw)
    count = AsyncMock(side_effect=AssertionError("no global frame counter"))
    monkeypatch.setattr(db_v2, "count_live_frames", count)
    await generate_backgrounds.run(session, p)
    assert p.status is ProjectStatus.enrich_1_ready
    count.assert_not_awaited()
    session.execute.assert_not_awaited()
    draw.assert_awaited_once()


async def test_background_partial_previous_status_validated_before_paid(monkeypatch, tmp_path):
    from app.orchestrator.steps import generate_backgrounds

    p = project(tmp_path)
    p.meta["plan_cinema_scene_scope"].pop("previous_status")
    draw = AsyncMock()
    monkeypatch.setattr(backgrounds_render, "render_missing", draw)
    with pytest.raises(ValueError, match="previous_status"):
        await generate_backgrounds.run(SimpleNamespace(), p)
    draw.assert_not_awaited()
