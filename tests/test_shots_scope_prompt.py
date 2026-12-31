"""Shots owns action/state sequencing and references to read-only speech only."""
import re
from pathlib import Path

PROMPT = Path(__file__).resolve().parents[1] / "templates/node_groups/plan_cinema/scenes_to_frames_plan_ru.md"


def text():
    return PROMPT.read_text(encoding="utf-8")


def test_shots_owns_filming_but_not_generated_image_prompts():
    prompt = text()
    assert "Ты одновременно ставишь действие и выбираешь его съёмку" in prompt
    fields = set(re.findall(r"^- `([^`]+)`:", prompt, flags=re.MULTILINE))
    assert not fields & {"план", "ракурс", "высота", "линза", "говорит", "реплика", "промт_картинки"}
    assert {"реплики_ids", "действие", "кто_где", "пространство", "съемка", "логика_ids"} <= fields


def test_shots_references_original_dialogue_instead_of_creating_speech():
    prompt = text()
    assert "начиная с 1" in prompt
    assert "Для шота без речи []" in prompt
    assert "Смена говорящего" in prompt
    assert "не объединяй весь разговор автоматически" in prompt
    assert "Не генерируй и не переписывай текст речи" in prompt
    assert "точными текстами и говорящими" in prompt
    assert "каждой исходной реплики создай ровно один шот" not in prompt.lower()


def test_shots_keeps_object_and_people_changes_not_prompt_creation():
    prompt = text()
    assert '"changes"' in prompt
    assert "holding" in prompt
    assert "appearance" in prompt
    assert "паспорт_локации" in prompt
    assert "{{РЕЧЬ}}" in prompt
    assert "отдельные промты/изображения старт/конец" in prompt
