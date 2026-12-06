"""Unified filming consumers: source choice, endpoint facts and stale background gates."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from app.services.plan_cinema import background_planning, backgrounds_render, image_prompts_v2
from app.services.plan_cinema.shot_camera import camera_plan_from_attrs
from tests.test_plan_cinema_prompts_v2 import TEMPLATE, sources
from tests.test_shot_filming import endpoint, shot


def unified():
    card, attrs, characters, backgrounds = sources()
    card.update(shot(card["id"]))
    card["съемка"]["начало"] = endpoint()
    card["съемка"]["начало"].update(план="крупный", фокус="START_FOCUS")
    card["съемка"]["конец"] = endpoint()
    card["съемка"]["конец"].update(план="общий", фокус="END_FOCUS")
    card["съемка"]["конец"]["ракурс"].update(горизонтальный="со спины", вертикальный="снизу под углом")
    attrs["кадры"] = [card]
    current = camera_plan_from_attrs(attrs)
    attrs["постановка_фонов"]["camera_source_key"] = current["source_key"]
    backgrounds["f17"]["camera_source_keys"] = [current["source_key"]]
    return card, attrs, characters, backgrounds


def frame(attrs):
    return SimpleNamespace(uuid="scene-id", number=1, attrs=attrs)


def test_background_jobs_read_filming_and_ignore_legacy_camera():
    _, attrs, _, _ = unified()
    before = copy.deepcopy(attrs)
    jobs = background_planning.build_jobs([frame(attrs)], "{{ШОТЫ}}", ("fake", "low"))
    camera = jobs[0]["shots"][0]["камера"]
    assert camera["камера_конец"]["крупность"] == "общий"
    assert camera["камера_конец"]["фокус"] == "END_FOCUS"
    assert jobs[0]["scenes"][0]["camera_source_key"] == camera_plan_from_attrs(attrs)["source_key"]
    assert attrs == before


def test_view_context_has_real_end_binding_and_endpoint_selection_start_wins():
    _, attrs, _, backgrounds = unified()
    context = backgrounds_render.view_context_from_scenes([frame(attrs)], backgrounds)["f17"]
    assert context["v07"]["_camera_source"] == "shots.съемка"
    assert context["v07"]["_camera_state"] == "начало"
    assert context["v08"]["_camera_state"] == "конец"
    assert context["v08"]["камера_конец"]["фокус"] == "END_FOCUS"
    backgrounds["f17"]["покрытие"][0]["конец"] = "v07"
    assert backgrounds_render.view_context_from_scenes([frame(attrs)], backgrounds)["f17"]["v07"]["_camera_state"] == "начало"


def test_image_compilation_uses_own_endpoint_size_angle_focus_and_accepts_no_fake_space():
    data = unified()
    result = image_prompts_v2.build_card(*data, TEMPLATE)["image_prompt_v2"]
    assert result["status"] == "ready", result["reasons"]
    assert "Крупность: крупный" in result["start"]["prompt"]
    assert "Крупность: общий" in result["end"]["prompt"]
    assert "со спины" in result["end"]["prompt"]
    assert "START_FOCUS" in result["start"]["prompt"] and "END_FOCUS" not in result["start"]["prompt"]
    assert "END_FOCUS" in result["end"]["prompt"] and "START_FOCUS" not in result["end"]["prompt"]


@pytest.mark.parametrize("invalid", [None, {"начало": {}}])
def test_missing_or_invalid_filming_does_not_fall_back_to_saved_camera(invalid):
    card, attrs, characters, backgrounds = unified()
    if invalid is None:
        card.pop("съемка")
    else:
        card["съемка"] = invalid
    with pytest.raises(ValueError, match="Шоты"):
        background_planning.build_jobs([frame(attrs)], "{{ШОТЫ}}", ("fake", "low"))
    with pytest.raises(ValueError, match="Шоты"):
        backgrounds_render.view_context_from_scenes([frame(attrs)], backgrounds)
    value = image_prompts_v2.build_card(card, attrs, characters, backgrounds, TEMPLATE)["image_prompt_v2"]
    assert value["status"] == "blocked" and "Шоты" in " ".join(value["reasons"])


def test_same_shot_ids_with_changed_filming_cannot_reuse_old_backgrounds():
    data = unified()
    data[0]["съемка"]["конец"]["фокус"] = "CHANGED FOCUS"
    value = image_prompts_v2.build_card(*data, TEMPLATE)["image_prompt_v2"]
    assert value["status"] == "blocked"
    assert "camera_source" in " ".join(value["reasons"])
    with pytest.raises(ValueError, match="camera_source"):
        backgrounds_render.view_context_from_scenes([frame(data[1])], data[3])


@pytest.mark.asyncio
async def test_persisted_legacy_ready_hash_is_rejected_before_reference_or_paid_calls(monkeypatch):
    from app.services.plan_cinema import image_prompt_refs_v2 as resolver

    card, attrs, characters, backgrounds = unified()
    card.pop("съемка")
    captured = {}
    digest = image_prompts_v2._digest

    def capture(value):
        captured.update(copy.deepcopy(value))
        return digest(value)

    with monkeypatch.context() as context:
        context.setattr(image_prompts_v2, "_digest", capture)
        image_prompts_v2.source_fingerprint(card, attrs, characters, backgrounds)
    captured.pop("camera_contract")
    captured.pop("scene_shots")
    captured["plans"]["постановка_камеры"] = copy.deepcopy(attrs["постановка_камеры"])
    for row in captured["registries"]["backgrounds"].values():
        row.pop("camera_source_keys", None)
    card["image_prompt_v2"] = {"version": 2, "status": "ready", "reasons": [],
        "source_fingerprint": digest(captured), "start": {"prompt": "old ready"}, "end": {"prompt": "old ready"}}

    async def current(*_args):
        return [frame(attrs)], characters, backgrounds

    async def forbidden(*_args):
        pytest.fail("artifact lookup must not happen for legacy-ready replay")

    monkeypatch.setattr(resolver, "_current_sources", current)
    monkeypatch.setattr(resolver, "_background_artifacts", forbidden)
    with pytest.raises(resolver.ImagePromptV2Error, match="stale source_fingerprint"):
        await resolver.resolve_card_refs(None, SimpleNamespace(), card)


def test_view_context_does_not_validate_unrelated_scene_or_legacy_background_without_coverage():
    unrelated = frame({"кадры": [{"id": "UNRELATED"}]})
    assert backgrounds_render.view_context_from_scenes([unrelated], {"f-old": {"промт": "legacy"}}) == {}
    _, attrs, _, backgrounds = unified()
    assert backgrounds_render.view_context_from_scenes([unrelated, frame(attrs)], backgrounds)["f17"]["v08"]["_camera_state"] == "конец"


@pytest.mark.parametrize("change", ["empty", "renamed", "duplicate_scene"])
def test_covered_shot_must_resolve_uniquely_before_background_context(change):
    _, attrs, _, backgrounds = unified()
    scenes = [frame(attrs)]
    if change == "empty":
        attrs["кадры"] = []
    elif change == "renamed":
        attrs["кадры"][0]["id"] = "OTHER"
    else:
        scenes.append(frame(copy.deepcopy(attrs)))
    with pytest.raises(ValueError, match="coverage.*unique|coverage.*missing"):
        backgrounds_render.view_context_from_scenes(scenes, backgrounds)


@pytest.mark.asyncio
@pytest.mark.parametrize("detail", ["missing current shot", "invalid съемка", "stale camera_source_keys"])
async def test_background_render_does_not_swallow_camera_validation_before_paid_boundary(monkeypatch, tmp_path, detail):
    from unittest.mock import AsyncMock

    from app.services.plan_cinema import apply

    _, _, _, backgrounds = unified()
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value=backgrounds))
    monkeypatch.setattr(backgrounds_render, "load_view_context", AsyncMock(side_effect=ValueError(detail)))
    render = AsyncMock(return_value=None)
    monkeypatch.setattr(backgrounds_render, "render_one", render)
    monkeypatch.setattr(backgrounds_render, "_commit_background_results", AsyncMock())
    monkeypatch.setattr(backgrounds_render, "build_background_prompt", lambda *_: {"prompt": "EMPTY VIEW", "style": ""})
    with pytest.raises(ValueError, match=detail):
        await backgrounds_render.render_missing(None, SimpleNamespace(id=4, data_dir=tmp_path, meta={}), force=True)
    render.assert_not_awaited()


def test_legacy_camera_does_not_affect_prompt_fingerprints():
    data = unified()
    before = image_prompts_v2.source_fingerprint(*data)
    whole_before = image_prompts_v2.fingerprint_sources([frame(data[1])], data[2], data[3], TEMPLATE)
    data[1]["постановка_камеры"] = {"source_key": "RETIRED", "шоты": []}
    assert image_prompts_v2.source_fingerprint(*data) == before
    assert image_prompts_v2.fingerprint_sources([frame(data[1])], data[2], data[3], TEMPLATE) == whole_before
