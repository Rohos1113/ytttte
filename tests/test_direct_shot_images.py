"""Offline own-node direct preparation; no providers or live database."""
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import apply, background_reference, nodes
from app.services.plan_cinema import direct_shot_images as service
from tests.test_direct_shot_prompts import data
from tests.test_plan_cinema_prompts_v2 import TEMPLATE


@pytest.fixture
def setup(monkeypatch, tmp_path):
    _, attrs, chars, location = data()
    attrs["фон"] = "f16"
    frame = SimpleNamespace(uuid="scene-uuid", attrs=attrs, number=1)
    backgrounds = {"f16": {"id": "f16", "location_id": attrs["паспорт_локации"]["id"], "background_plan_version": 2}}
    monkeypatch.setattr(background_reference, "reference_info", Mock(return_value={**location, "location_code": "f16"}))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value=chars))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value=backgrounds))
    monkeypatch.setattr(apply, "write_scene_attrs", AsyncMock())
    monkeypatch.setattr(nodes, "_read_master", Mock(return_value=TEMPLATE))
    return SimpleNamespace(data_dir=tmp_path, meta={}), frame, chars, backgrounds, SimpleNamespace(commit=AsyncMock())


def test_compile_selection_preserves_all_raw_and_other_card_outputs(setup):
    project, frame, chars, backgrounds, _ = setup
    original = copy.deepcopy(frame.attrs)
    cards, selected = service.compile_cards(project, frame, chars, backgrounds, TEMPLATE, ["S1-K1"])
    assert [card["id"] for card in selected] == ["S1-K1"]
    assert selected[0]["image_prompt"]["status"] == "ready"
    assert cards[1] == original["кадры"][1]
    assert frame.attrs == original
    for key in ("пространство", "съемка", "действие"):
        assert cards[0][key] == original["кадры"][0][key]


@pytest.mark.parametrize("ids", [["missing"], []])
def test_selection_fail_closed(setup, ids):
    project, frame, chars, backgrounds, _ = setup
    with pytest.raises(ValueError, match="Выбранные шоты"):
        service.compile_cards(project, frame, chars, backgrounds, TEMPLATE, ids)


def test_missing_full_reference_blocks_without_fallback(setup, monkeypatch):
    project, frame, chars, backgrounds, _ = setup
    monkeypatch.setattr(background_reference, "reference_info", Mock(return_value={"ready": False}))
    with pytest.raises(ValueError, match="референс"):
        service.compile_cards(project, frame, chars, backgrounds, TEMPLATE)


def test_unready_location_allows_prompt_compile_when_requested(setup, monkeypatch):
    project, frame, chars, backgrounds, _ = setup
    monkeypatch.setattr(background_reference, "reference_info", Mock(return_value={"ready": False}))
    cards, selected = service.compile_cards(
        project, frame, chars, backgrounds, TEMPLATE, allow_unready_location=True,
    )
    contract = selected[0]["image_prompt"]
    assert contract["status"] == "ready"
    assert contract["location"]["ready"] is False
    assert contract["location"]["location_id"] == frame.attrs["паспорт_локации"]["id"]


async def test_prepare_shot_publishes_only_target_card(setup):
    project, frame, _, _, session = setup
    original = copy.deepcopy(frame.attrs)
    card = await service.prepare_shot(session, project, frame, "S1-K1")
    assert card["id"] == "S1-K1" and card["image_prompt"]["status"] == "ready"
    apply.write_scene_attrs.assert_awaited_once()
    args = apply.write_scene_attrs.await_args.args
    assert args[2] == "scene-uuid"
    assert args[3]["кадры"][1] == original["кадры"][1]
    session.commit.assert_awaited_once()


def test_direct_frames_rejects_legacy_and_ignores_inactive(setup):
    _, frame, _, _, _ = setup
    assert service.direct_frames([frame])
    assert not service.direct_frames([])
    frame.attrs["кадры"].append({"id": "legacy"})
    assert not service.direct_frames([frame])
    frame.attrs["кадры"][-1]["активен"] = False
    assert service.direct_frames([frame])


async def test_prepare_frames_compiles_all_before_first_publish(setup):
    project, frame, _, _, session = setup
    invalid = SimpleNamespace(uuid="other", attrs=copy.deepcopy(frame.attrs), number=2)
    invalid.attrs.pop("паспорт_локации")
    original = copy.deepcopy(frame.attrs)
    with pytest.raises(ValueError, match="паспорт"):
        await service.prepare_frames(session, project, [frame, invalid], template=TEMPLATE)
    apply.write_scene_attrs.assert_not_awaited()
    session.commit.assert_not_awaited()
    assert frame.attrs == original


async def test_prepare_frames_publishes_and_commits_complete_direct_contract(setup):
    project, frame, _, _, session = setup
    assert await service.prepare_frames(session, project, [frame], template=TEMPLATE) == 2
    apply.write_scene_attrs.assert_awaited_once()
    session.commit.assert_awaited_once()
    assert all(card["image_prompt"]["source_mode"] == "shots_direct_v1" for card in frame.attrs["кадры"])
