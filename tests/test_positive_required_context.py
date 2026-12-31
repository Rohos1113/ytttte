import copy

from app.services.plan_cinema.direct_shot_prompts import build_card
from tests.test_direct_shot_prompts import data
from tests.test_plan_cinema_prompts_v2 import TEMPLATE


def test_mixed_absence_and_other_person_emotion_are_context_not_literal_prompt():
    shot, attrs, characters, location = data()
    before = copy.deepcopy(shot)
    shot["кто_где"] += " Других персонажей на старте нет."
    shot["эмоции"] = "Сдержанность Амиры при входе; спокойная деловитость Лидии."
    characters["c99"] = {"id": "c99", "имя": "Амира"}
    original = copy.deepcopy(shot)
    card = build_card(shot, attrs, characters, location, TEMPLATE, metadata_only=True)
    assert card["image_prompt"]["status"] == "ready"
    state = card["image_prompt"]["start"]
    required = "\n".join(state["required_text"])
    assert "Других персонажей на старте нет" not in required
    assert "Сдержанность Амиры" not in required
    assert state["shot_data"]["source_context"]["эмоции"] == original["эмоции"]
    assert state["shot_data"]["source_context"]["камера"] == original["съемка"]["начало"]
    assert shot == original
    assert any("место:" in value for value in state["required_text"])
