"""A representative frame must keep the chosen endpoint's cast/camera/references."""
# ruff: noqa: F811
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema import image_prompt_refs_v2 as resolver
from tests.test_direct_shot_refs import world  # noqa: F401


def selected_frame(world):
    payload = world.card["image_prompt_v2"]
    payload["start"] = copy.deepcopy(payload["end"])
    payload["end"] = None
    payload["image_selection"] = {
        "kind": "frame", "source_phase": "end", "reason": "Представить завершение действия",
        "source_quote": world.card["съемка"]["задача"],
    }
    return payload


async def test_frame_selection_uses_one_verified_endpoint_without_a_pair(world):
    selected_frame(world)
    result = await resolver.resolve_card_refs(None, world.project, world.card)
    assert result.refs[0] == world.path
    assert result.prompt == world.card["image_prompt_v2"]["start"]["prompt"]


async def test_frame_selection_rejects_cast_from_another_moment(world):
    payload = selected_frame(world)
    payload["start"]["visible_characters"] = []
    with pytest.raises(resolver.ImagePromptV2Error, match="selected frame visible cast"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_frame_selection_rejects_wrong_endpoint_camera_even_with_current_fingerprint(world):
    payload = selected_frame(world)
    payload["start"]["shot_data"]["камера"]["точка"] = "Камера другого момента"
    with pytest.raises(resolver.ImagePromptV2Error, match="selected frame"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_frame_selection_rejects_unrelated_reason_quote(world):
    payload = selected_frame(world)
    payload["image_selection"]["source_quote"] = "Не существующая в источнике причина"
    with pytest.raises(resolver.ImagePromptV2Error, match="selected frame"):
        await resolver.resolve_card_refs(None, world.project, world.card)


async def test_frame_selection_never_exposes_a_second_endpoint(world):
    selected_frame(world)
    with pytest.raises(resolver.ImagePromptV2Error, match="selected frame"):
        await resolver.resolve_card_refs(None, world.project, world.card, phase="end")
