"""Offline acceptance of direct Shots compilation without prepared BGs."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema import direct_shot_prompts as direct
from tests.test_image_prompt_endpoint_state import scene
from tests.test_plan_cinema_prompts_v2 import TEMPLATE


def data():
    shot, attrs, characters, _ = scene()
    attrs.pop("постановка_фонов", None)
    attrs.pop("постановка_камеры", None)
    attrs["паспорт_локации"]["description"] = "Стол в центре, дверь у восточной стены; геометрия неизменна."
    location = {"code": "f16", "location_id": attrs["паспорт_локации"]["id"], "key": "full-ref", "sha256": "a" * 64,
        "path": "reference.png", "manifest": "reference.json", "ready": True, "prompt": "Full room geometry", "layout": "two_views_9x16",
        "view_orientations": {"upper": "north", "lower": "south"},
        "instruction": "Использовать полный исходник для геометрии, не кропать панели; снять собственную перспективу."}
    return shot, attrs, characters, location


def test_no_bg_plan_compiles_independent_world_camera_appearance_without_mutation():
    args = data()
    original = copy.deepcopy(args)
    card = direct.build_card(*args, TEMPLATE)
    value = card["image_prompt"]
    assert value["status"] == "ready", value["reasons"]
    assert value["version"] == 2 and value["source_mode"] == "shots_direct_v1"
    assert value["location"] == args[3] == value["start"]["location"]
    assert "у стола" in value["start"]["prompt"] and "у двери" in value["end"]["prompt"]
    assert "у стола" not in value["end"]["prompt"] and "Поворачивается и идёт" not in value["start"]["prompt"]
    assert value["start"]["visible_characters"][0]["code"] == "c03"
    assert value["end"]["visible_characters"][0]["code"] == "c12"
    assert "Image 1 — полный референс локации целиком" in value["end"]["prompt"]
    assert len(value["start"]["prompt"]) <= 4877 and len(value["end"]["prompt"]) <= 4877
    assert args == original


@pytest.mark.parametrize("fault", ["passport", "reference", "not_ready", "location_mismatch", "dynamic_final", "oversize"])
def test_missing_or_unproved_sources_block_and_clear_old_output(fault):
    shot, attrs, chars, location = data()
    shot["промт_картинки"] = "OLD READY"
    if fault == "passport":
        attrs.pop("паспорт_локации")
    elif fault == "reference":
        location.pop("sha256")
    elif fault == "not_ready":
        location["ready"] = False
    elif fault == "location_mismatch":
        location["location_id"] = "elsewhere"
    elif fault == "dynamic_final":
        attrs["кадры"] = [shot]
        shot["anchor"] = False
        shot["съемка"]["стык"].update(следующий=None, тип="конец сцены")
    result = direct.build_card(shot, attrs, chars, location, TEMPLATE + ("X" * 5000 if fault == "oversize" else ""))
    assert result["image_prompt"]["status"] == "blocked"
    assert result["image_prompt"]["reasons"] and result["image_prompt"]["end"] is None
    assert result["промт_картинки"] == ""


@pytest.mark.parametrize("field", ["shots", "initial", "terminal", "passport", "sha256", "instruction", "layout", "key"])
def test_fingerprint_tracks_source_not_bg_plan_or_generated_outputs(field):
    shot, attrs, chars, location = data()
    before = direct.source_fingerprint(shot, attrs, chars, location)
    shot["промт_картинки"] = "NEW OUTPUT"
    shot["фон_код"] = "f99"
    attrs["постановка_фонов"] = {"anything": "ignored legacy"}
    location["path"] = "new-absolute-machine-path.png"
    assert direct.source_fingerprint(shot, attrs, chars, location) == before
    if field == "shots":
        attrs["кадры"][1]["съемка"]["конец"]["фокус"] = "changed"
    elif field == "initial":
        attrs["начальное_состояние"] = {"c03": {"zone": "у окна"}}
    elif field == "terminal":
        attrs["конечное_состояние"] = {"changed": {}}
    elif field == "passport":
        attrs["паспорт_локации"]["description"] = "changed"
    else:
        location[field] = "changed"
    assert direct.source_fingerprint(shot, attrs, chars, location) != before


def test_final_static_world_allows_own_end_camera():
    _, attrs, chars, location = data()
    final = copy.deepcopy(attrs["кадры"][1])
    attrs["кадры"] = [final]
    final["съемка"]["конец"]["точка"] = "У другой стены"
    value = direct.build_card(final, attrs, chars, location, TEMPLATE)["image_prompt"]
    assert value["status"] == "ready", value["reasons"]
    assert "У другой стены" in value["end"]["prompt"] and "У другой стены" not in value["start"]["prompt"]


def test_prompt_collection_allows_unproven_terminal_end():
    """Prompt collection must not drop a scene because its last END is not provable."""
    _, attrs, chars, location = data()
    final = copy.deepcopy(attrs["кадры"][1])
    attrs["кадры"] = [final]
    final["реплика"] = "New words"
    strict = direct.build_card(final, attrs, chars, location, TEMPLATE)
    assert strict["image_prompt"]["status"] == "blocked"
    value = direct.build_card(final, attrs, chars, location, TEMPLATE, allow_unproven_end=True)
    contract = value["image_prompt"]
    assert contract["status"] == "ready", contract["reasons"]
    assert contract["start"] and contract["end"]
    assert value["промт_картинки"] and value["промт_картинки_конец"]


def test_unknown_template_person_cannot_become_visible():
    args = data()
    assert direct.build_card(*args, TEMPLATE + " c99")["image_prompt"]["status"] == "blocked"


def test_actual_default_template_does_not_require_a_preselected_background_view():
    from pathlib import Path

    template = Path("templates/node_groups/plan_cinema/image_prompts_camera_v2_ru.md").read_text(encoding="utf-8")
    args = data()
    value = direct.build_card(*args, template)["image_prompt"]
    assert value["status"] == "ready", value["reasons"]
    for endpoint in (value["start"], value["end"]):
        assert "один выбранный вид фона" not in endpoint["prompt"]
        assert "Полный референс — геометрия декорации" in endpoint["prompt"]
        assert "Не добавляй подписи, номера" in endpoint["prompt"]
        assert len(endpoint["prompt"]) <= 4877
    oversize = direct.build_card(*args, template + "X" * 4877)["image_prompt"]
    assert oversize["status"] == "blocked" and oversize["start"] is None and oversize["end"] is None
