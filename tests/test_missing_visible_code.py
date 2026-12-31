"""Missing visible-person codes must not break the shot-prompt compiler."""
from __future__ import annotations

from app.services.plan_cinema import direct_shot_prompts as compiler
from tests.test_direct_shot_prompts import TEMPLATE, data


def test_visible_person_without_code_is_ignored():
    shot, attrs, characters, location = data()
    shot["съемка"]["начало"]["видимые"].append({
        "код": None,
        "часть_тела": "Фоновая фигура",
        "место_в_изображении": "слева",
    })
    value = compiler.build_card(shot, attrs, characters, location, TEMPLATE)["image_prompt"]
    assert value["status"] == "ready", value["reasons"]
    assert [person["code"] for person in value["start"]["visible_characters"]] == ["c03"]
    assert "None" not in value["start"]["prompt"]


def test_human_absence_filter_ignores_missing_visible_code():
    filtered = compiler.filter_human_absence(
        "Аделфус (c03) у двери; Наблюдатель c13 вне кадра.",
        {"c03": {"имя": "Аделфус"}, "c13": {"имя": "Наблюдатель"}},
        {"c03", None},
    )
    assert "Аделфус" in filtered
    assert "c13" not in filtered and "Наблюдатель" not in filtered
