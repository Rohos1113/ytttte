"""Complete world context must never expand the endpoint's drawable cast."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema import direct_shot_prompts as compiler
from tests.test_direct_shot_prompts import TEMPLATE, data


def context_data():
    shot, attrs, characters, location = data()
    characters["c13"] = {"id": "c13", "имя": "Наблюдатель"}
    shot["кто_где"] = "Аделфус (c03) — у стола. Наблюдатель (c13) — у дальней стены."
    shot["позы"] = "Аделфус (c03) сидит; Наблюдатель (c13) стоит."
    shot["эмоции"] = "Наблюдатель (c13) тревожен."
    shot["пространство"]["state"]["c13"] = {"zone": "у дальней стены", "pose": "стоит", "appearance": "c13", "visible": True}
    attrs["кадры"][1]["пространство"]["state"]["c13"] = copy.deepcopy(shot["пространство"]["state"]["c13"])
    return shot, attrs, characters, location


def test_full_world_context_retained_but_offscreen_not_drawable_and_not_referenced():
    args = context_data()
    result = compiler.build_card(*args, TEMPLATE)["image_prompt_v2"]
    assert result["status"] == "ready", result["reasons"]
    start = result["start"]
    assert [person["code"] for person in start["visible_characters"]] == ["c03"]
    assert "Аделфус (c03) — у стола." in start["shot_data"]["кто_где"]
    assert "Наблюдатель" not in start["prompt"] and "c13" not in start["prompt"]
    assert "Персонажи в кадре: c03" in start["prompt"]
    assert start["shot_data"]["исключения"] == ""
    assert "ИСКЛЮЧЕНИЕ ЛЮДЕЙ" not in start["prompt"]
    assert start["shot_data"]["контекст_мира"] in start["required_text"]
    assert "Внешность только по референсам: c03." in start["prompt"]
    assert "Внешность только по референсам: c03, c13" not in start["prompt"]


@pytest.mark.parametrize("variant", [False, True])
def test_duplicate_visible_identity_or_appearance_is_blocked(variant):
    shot, attrs, characters, location = context_data()
    row = copy.deepcopy(shot["съемка"]["начало"]["видимые"][0])
    if variant:
        row["код"] = "c12"
    shot["съемка"]["начало"]["видимые"].append(row)
    value = compiler.build_card(shot, attrs, characters, location, TEMPLATE)["image_prompt_v2"]
    assert value["status"] == "blocked"


def test_empty_cast_keeps_world_context_and_explicit_no_humans():
    shot, attrs, characters, location = context_data()
    shot["съемка"]["начало"]["видимые"] = []
    value = compiler.build_card(shot, attrs, characters, location, TEMPLATE)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    start = value["start"]
    assert start["visible_characters"] == []
    assert "КОНТЕКСТ МИРА" not in start["prompt"]
    assert "ИСКЛЮЧЕНИЕ ЛЮДЕЙ" not in start["prompt"]
    assert "c03" not in start["prompt"] and "c13" not in start["prompt"]
    assert start["shot_data"]["исключения"] == ""


def test_long_llm_metadata_is_not_subject_to_final_image_prompt_limit():
    args = data()
    template = TEMPLATE + "\n" + "M" * 5000
    normal = compiler.build_card(*args, template)["image_prompt_v2"]
    assert normal["status"] == "blocked"
    metadata = compiler.build_card(*args, template, metadata_only=True)["image_prompt_v2"]
    assert metadata["status"] == "ready", metadata["reasons"]
    assert len(metadata["start"]["prompt"]) > 5000
    from app.services.plan_cinema.direct_prompt_node import finalize

    with pytest.raises(ValueError, match="ничего не обрезано"):
        finalize(metadata["start"]["prompt"], metadata["start"], {}, "")


@pytest.mark.parametrize("template", ["", "{{кадр_id}}", TEMPLATE + "{{UNKNOWN}}"])
def test_metadata_mode_still_requires_exact_template_placeholders(template):
    value = compiler.build_card(*data(), template, metadata_only=True)["image_prompt_v2"]
    assert value["status"] == "blocked"
