"""Positive frame prompts omit location prose and absent-person blocks."""
from __future__ import annotations

from app.services.plan_cinema import direct_shot_prompts as compiler
from tests.test_direct_shot_prompts import TEMPLATE, data


def test_positive_frame_render_keeps_visible_people_camera_objects_and_cardinal_orientation_only():
    shot, attrs, characters, location = data()
    characters["c13"] = {"id": "c13", "имя": "Наблюдатель"}
    shot["кто_где"] = "Наблюдатель c13 у стола; сын c03 у входа."
    shot["позы"] = "Наблюдатель c13 сидит; сын c03 стоит."
    shot["эмоции"] = "Наблюдатель спокоен; сын внимателен."
    shot["съемка"]["задача"] = "Показать стол и вход, сын смотрит на дверь."
    shot["съемка"]["начало"]["направление"] = "На север: стол и вход, южная дверь и северная перегородка."
    value = compiler.build_card(shot, attrs, characters, location, TEMPLATE, metadata_only=True)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    start = value["start"]
    text = start["prompt"]
    assert "Наблюдатель" not in text and "c13" not in text and "сын c03" in text
    assert "КОНТЕКСТ ЛОКАЦИИ" not in text and "ГЕОМЕТРИЯ ЛОКАЦИИ" not in text
    assert "ИСКЛЮЧЕНИЕ ЛЮДЕЙ" not in text and "вне кадра" not in text
    assert "Image 1" in text and "Внешность только по референсам: c03." in text
    assert "север" in text.lower() and "Оси:" not in text
    assert "южная дверь" in text and "северная перегородка" in text
    assert not any(code in text for code in ("c01", "c04"))
    assert "сын c03 у входа." in start["shot_data"]["кто_где"]
    assert "Наблюдатель" not in start["shot_data"]["кто_где"]
    assert start["shot_data"]["геометрия_локации"] == ""
    assert start["shot_data"]["исключения"] == ""


def test_absent_record_is_removed_whole_even_when_its_patronymic_matches_visible_name():
    raw = ("Мать (c02) Аделфуса — на стуле в 0,55 м от стола. Спереди стол, сзади стена.\n\n"
           "Аделфус (c03) — у двери в 1,20 м. Справа окно, слева стол.")
    filtered = compiler.filter_human_absence(raw, {"c02": {"имя": "Мать"}, "c03": {"имя": "Аделфус"}}, {"c03"})
    assert "0,55" not in filtered and "на стуле" not in filtered and "сзади стена" not in filtered
    assert "Аделфус (c03) — у двери в 1,20 м. Справа окно, слева стол." in filtered


def test_human_absence_filter_preserves_objects_and_cardinals_without_mutating_source():
    raw = "Мать c02 у двери; дверь на юге, окно на востоке; отец c01 вне кадра."
    filtered = compiler.filter_human_absence(raw, {"c01": {"имя": "отец"}, "c02": {"имя": "мать"}}, {"c02"})
    assert "c02" in filtered and "дверь на юге" in filtered and "окно на востоке" in filtered
    assert "c01" not in filtered and "отец" not in filtered and "вне кадра" not in filtered
    assert raw.endswith("отец c01 вне кадра.")
