import json

import pytest

from app.services.plan_cinema.nodes import _scene_style_problems
from app.services.plan_scenes import PlanScenesError, check_plan_coverage, parse_plan_reply


def payload():
    return {
        "пункты": [{"код": "P1", "текст": "Иван закрывает дверь"}],
        "сцены": [{
            "номер": 1, "id_плана": ["P1"],
            "место": "комната, день", "персонажи": ["Иван"], "предметы": [],
            "событие": "Иван закрывает дверь", "примечание": "",
            "сцена": "Иван закрывает дверь.", "сцена_вставка": False,
            "возврат_к_сцене": 0, "продолжение_фона": False, "кадров_макс": 0,
        }],
    }


def test_full_card_roundtrip_and_short_scene():
    points, scenes = parse_plan_reply(json.dumps(payload()), require_card=True)
    assert scenes[0]["персонажи"] == ["Иван"]
    assert scenes[0]["место"] == "комната, день"
    assert check_plan_coverage(points, scenes)["passed"]
    assert _scene_style_problems(scenes) == []
    scenes[0]["сцена"] = "Иван закрывает дверь. " * 200
    assert _scene_style_problems(scenes) == []


@pytest.mark.parametrize("key", list(payload()["сцены"][0]))
def test_missing_card_fields_rejected(key):
    data = payload()
    del data["сцены"][0][key]
    with pytest.raises(PlanScenesError):
        parse_plan_reply(json.dumps(data), require_card=True)


@pytest.mark.parametrize("key", ["место", "событие", "сцена"])
def test_empty_text_rejected(key):
    data = payload()
    data["сцены"][0][key] = ""
    with pytest.raises(PlanScenesError):
        parse_plan_reply(json.dumps(data), require_card=True)


def test_more_than_forty_scenes_and_ten_points_allowed():
    points = [(f"P{i}", f"Действие {i}") for i in range(1, 62)]
    scenes = [{"номер": i, "id_плана": [f"P{i}"]} for i in range(1, 62)]
    assert check_plan_coverage(points, scenes)["passed"]
