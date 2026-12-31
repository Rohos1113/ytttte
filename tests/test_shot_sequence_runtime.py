from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services.plan_cinema import nodes


async def test_nonvo_shots_get_registry_no_quota_and_preserve_camera(monkeypatch):
    shot = {
        "id": "S1-K1", "действие": "Иван входит.", "кто_где": "Иван (c01) у двери",
        "план": "ОБЩИЙ", "ракурс": "3/4", "высота": "снизу вверх",
        "реплика": "Привет.", "говорит": "c01",
    }
    monkeypatch.setattr(nodes, "_read_master", lambda *a: "{{СЦЕНА}} {{РЕЧЬ}} {{ФОН}}")
    ask = AsyncMock(return_value={"ops": [{"fields": {"кадры": [shot]}}]})
    monkeypatch.setattr(nodes, "_ask_json", ask)
    result = await nodes._plan_scene_shots(
        SimpleNamespace(id=4), "shots", {"id": "u1", "номер": 1, "место": "дом"},
        {"тип": "монолог", "реплики": [{"кто": "c01", "текст": "Привет."}]},
        None, registry=[{"id": "c01", "имя": "Иван"}],
    )
    assert '"имя": "Иван"' in ask.await_args.args[2]
    assert "от 2 до 6" not in ask.await_args.args[3]
    assert result.kadry[0]["план"] == "ОБЩИЙ"
    assert result.kadry[0]["ракурс"] == "3/4"
    assert result.kadry[0]["высота"] == "снизу вверх"
    assert not result.problems


def test_image_prompt_keeps_instant_and_camera_before_long_background():
    text = nodes._shot_prompt_from_fields(
        {"кто_где": "Камера у двери, Иван в центре", "позы": "Правая рука на ручке",
         "действие": "Входит, закрывает дверь и садится"},
        {"место": "Дом"}, {"описание": "Стены светлые. " * 600},
    )
    assert "Камера у двери" in text
    assert "Правая рука на ручке" in text
    assert "закрывает дверь и садится" not in text
    assert "35 мм" not in text
    assert len(text) <= 4700
