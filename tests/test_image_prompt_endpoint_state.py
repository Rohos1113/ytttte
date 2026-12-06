"""Physical endpoint regression tests: no network, database or generated media."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema import image_prompts_v2 as compiler
from app.services.plan_cinema.shot_camera import camera_plan_from_attrs
from tests.test_plan_cinema_prompts_v2 import TEMPLATE, sources
from tests.test_shot_filming import endpoint


def scene():
    card, attrs, chars, bgs = sources()
    card.update(id="S1-K1", действие="Поворачивается и идёт к двери", кто_где="Аделфус (c03) — у стола.", позы="Сидит лицом на запад.")
    start = {"c03": {"zone": "у стола", "pose": "сидит", "facing": "на запад", "appearance": "c03", "holding": [], "visible": True}}
    end = {"c03": {**start["c03"], "zone": "у двери", "pose": "стоит", "facing": "на восток", "appearance": "c12"}}
    card["пространство"] = {"state": copy.deepcopy(start), "changes": []}
    for state in ("начало", "конец"):
        card["съемка"][state] = endpoint("c03")
    card["съемка"]["стык"].update(следующий="S1-K2", тип="склейка")
    following = copy.deepcopy(card)
    following.update(id="S1-K2", действие="Фиксация результата: стоит у двери без нового движения.", кто_где="Аделфус (c03) — у двери.", позы="Стоит лицом на восток.")
    following["съемка"]["стык"].update(следующий=None, тип="конец сцены")
    following["пространство"] = {"state": end, "changes": [
        {"entity": "c03", "field": field, "from": start["c03"][field], "to": value, "action": "В S1-K1 достигнут результат"}
        for field, value in end["c03"].items() if start["c03"][field] != value]}
    attrs.update(кадры=[card, following], начальное_состояние=start, конечное_состояние=end)
    for binding in (attrs["постановка_фонов"]["шоты"][0], bgs["f17"]["покрытие"][0]):
        binding["shot_id"] = card["id"]
    refresh(attrs, bgs)
    return card, attrs, chars, bgs


def refresh(attrs, bgs):
    key = camera_plan_from_attrs(attrs)["source_key"]
    attrs["постановка_фонов"]["camera_source_key"] = key
    bgs["f17"]["camera_source_keys"] = [key]


def test_end_uses_verified_next_start_world_pose_facing_and_independent_appearance():
    data = scene()
    before = copy.deepcopy(data)
    value = compiler.build_card(*data, TEMPLATE)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    assert "у стола" in value["start"]["prompt"]
    assert "у двери" in value["end"]["prompt"] and "у стола" not in value["end"]["prompt"]
    assert "на восток" in value["end"]["prompt"] and "на запад" not in value["end"]["prompt"]
    assert [p["code"] for p in value["start"]["visible_characters"]] == ["c03"]
    assert [p["code"] for p in value["end"]["visible_characters"]] == ["c12"]
    assert data == before


@pytest.mark.parametrize("fault", ["from", "unannounced", "next_id", "terminal_only"])
def test_unproved_end_blocks_instead_of_reusing_start(fault):
    card, attrs, chars, bgs = scene()
    if fault == "from":
        attrs["кадры"][1]["пространство"]["changes"][0]["from"] = "WRONG"
    elif fault == "unannounced":
        attrs["кадры"][1]["пространство"]["state"]["c03"]["zone"] = "TELEPORT"
    elif fault == "next_id":
        card["съемка"]["стык"]["следующий"] = "S1-K99"
    else:
        attrs["кадры"] = [card]
        card["съемка"]["стык"].update(следующий=None, тип="конец сцены")
    refresh(attrs, bgs) if fault != "next_id" else None
    result = compiler.build_card(card, attrs, chars, bgs, TEMPLATE)["image_prompt_v2"]
    assert result["status"] == "blocked", result
    assert result["end"] is None


@pytest.mark.parametrize("talks", [False, True])
def test_final_explicit_result_anchor_keeps_world_static_independent_of_camera(talks):
    _, attrs, chars, bgs = scene()
    final = copy.deepcopy(attrs["кадры"][-1])
    attrs["кадры"] = [final]
    final["съемка"]["конец"].update(план="общий", точка="У противоположной стены", фокус="Дверь и фигура в резкости")
    if talks:
        final["реплика"] = "New words"
    binding = attrs["постановка_фонов"]["шоты"][0]
    binding["shot_id"] = final["id"]
    bgs["f17"]["покрытие"][0]["shot_id"] = final["id"]
    refresh(attrs, bgs)
    result = compiler.build_card(final, attrs, chars, bgs, TEMPLATE)["image_prompt_v2"]
    assert result["status"] == ("blocked" if talks else "ready"), result["reasons"]
    if not talks:
        assert "у двери" in result["start"]["prompt"] and "у двери" in result["end"]["prompt"]
        assert "У противоположной стены" in result["end"]["prompt"]


def test_identity_world_place_survives_variant_substitution():
    data = scene()
    data[0]["пространство"]["state"]["c03"]["appearance"] = "c12"
    data[1]["начальное_состояние"]["c03"]["appearance"] = "c12"
    data[1]["кадры"][1]["пространство"]["changes"] = [c for c in data[1]["кадры"][1]["пространство"]["changes"] if c["field"] != "appearance"]
    refresh(data[1], data[3])
    value = compiler.build_card(*data, TEMPLATE)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    assert "у стола" in value["start"]["prompt"]
    assert "c12" in value["start"]["prompt"] and "c03" not in value["start"]["prompt"]


def test_terminal_world_state_invalidates_ready_fingerprints_but_generated_outputs_do_not():
    from types import SimpleNamespace

    data = scene()
    frames = [SimpleNamespace(uuid="scene", number=1, attrs=data[1])]
    source = compiler.source_fingerprint(*data)
    project = compiler.fingerprint_sources(frames, data[2], data[3], TEMPLATE)
    data[0]["промт_картинки"] = "NEW GENERATED OUTPUT"
    assert compiler.source_fingerprint(*data) == source
    assert compiler.fingerprint_sources(frames, data[2], data[3], TEMPLATE) == project
    data[1]["конечное_состояние"]["c03"]["zone"] = "CHANGED_TERMINAL"
    assert compiler.source_fingerprint(*data) != source
    assert compiler.fingerprint_sources(frames, data[2], data[3], TEMPLATE) != project
