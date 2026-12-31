"""Offline wiring: Shots own filming and preserve source/world contracts."""
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services.plan_cinema import nodes
from app.services.plan_cinema.shot_logic_coverage import logic_coverage_problems


def filming():
    return {
        "задача": "Показать слушающего, пока отец произносит исходную реплику",
        "начало": {
            "план": "крупный",
            "ракурс": {"горизонтальный": "спереди", "вертикальный": "сверху под углом", "показ": "прямой обзор"},
            "точка": "между южной дверью и столом, восточнее прохода",
            "высота": "чуть выше глаз сына",
            "направление": "на лицо сына, к северному краю стола",
            "фокус": "Лицо сына резкое; фон размыт",
            "видимые": [{"код": "c02", "часть_тела": "лицо", "место_в_изображении": "центр"}],
        },
        "конец": {
            "план": "средне-крупный",
            "ракурс": {"горизонтальный": "спереди справа три четверти", "вертикальный": "на уровне объекта", "показ": "прямой обзор"},
            "точка": "у южной двери, восточнее прохода",
            "высота": "глаза сына",
            "направление": "на сына, к столу",
            "фокус": "Лицо сына резкое; фон размыт",
            "видимые": [{"код": "c02", "часть_тела": "голова и плечи", "место_в_изображении": "центр"}],
        },
        "движение": "Отъезд по свободному проходу к южной двери, спокойно",
        "стык": {"следующий": "S1-K2", "тип": "склейка", "причина": "ответ сына"},
    }


def source_speech():
    return {"реплики": [
        {"кто": "c01", "текст": "Мы решили. Ты пойдёшь."},
        {"кто": "c02", "текст": "Хорошо."},
    ]}


def raw_shots():
    return [
        {"id": "S1-K1", "действие": "Сын слушает отца.", "логика_ids": [1],
         "реплики_ids": [1], "кто_где": "Сын (c02) у восточного края стола.",
         "позы": "Сын стоит, смотрит на отца.",
         "пространство": {"changes": [{"entity": "c02", "field": "zone", "from": None,
                                      "to": "у восточного края стола", "action": "исходная точка"}]},
         "съемка": filming()},
        {"id": "S1-K2", "действие": "Сын соглашается, оставаясь на месте.",
         "логика_ids": [2], "реплики_ids": [2],
         "кто_где": "Сын (c02) у восточного края стола.",
         "позы": "Сын стоит, смотрит на отца.", "пространство": {"changes": []},
         "съемка": {**filming(), "стык": {"следующий": None, "тип": "конец сцены", "причина": "Ответ дан"}}},
    ]


def test_normalize_retains_deep_nested_filming_without_aliasing_or_rewriting_state():
    source = raw_shots()
    speech = source_speech()
    scene = {"id": "scene-id", "номер": 1, "место": "Дом", "фон": ""}
    before = copy.deepcopy((source, speech, scene))

    normalized = nodes._normalize_kadry(source, speech, scene)

    assert (source, speech, scene) == before
    for original, row in zip(source, normalized, strict=True):
        for field in ("съемка", "логика_ids", "кто_где", "позы", "пространство"):
            assert row[field] == original[field]
        assert row["съемка"] is not original["съемка"]
    assert normalized[0]["реплики"] == [speech["реплики"][0]]
    assert normalized[1]["реплики"] == [speech["реплики"][1]]
    assert [reply for row in normalized for reply in row["реплики"]] == speech["реплики"]
    assert normalized[0]["реплики"][0]["кто"] == "c01"  # Speaker is not the visible listener.
    assert all(not {"говорит", "реплика", "реплика_id", "номер"} & row.keys() for row in normalized)
    normalized[0]["съемка"]["начало"]["видимые"][0]["код"] = "c99"
    assert source[0]["съемка"]["начало"]["видимые"][0]["код"] == "c02"


async def test_plan_scene_shots_sends_filming_requirement_and_preserves_source_contracts(monkeypatch, tmp_path):
    source = raw_shots()
    for shot in source:
        shot["пространство"] = {"initial": {}, "changes": []}
        block = shot["съемка"]
        block["точность"] = "старт/конец"
        block["причина_пары"] = "Крупное лицо в начале не будет видно отдельно после отъезда."
        block["изменения"] = {field: "отъезд камеры" for field in block["начало"]
                              if block["начало"][field] != block["конец"][field]}
    speech = source_speech()
    logic = {"таймлайн": [{"порядок": 1, "что_делает": "Отец требует", "реплика": 1},
                          {"порядок": 2, "что_делает": "Сын соглашается", "реплика": 2}]}
    scene = {"id": "scene-id", "номер": 1, "место": "Дом",
             "паспорт_локации": {"description": "Стол на севере; вход на юге"}}
    registry = [{"id": "c01", "имя": "Отец"}, {"id": "c02", "имя": "Сын"}]
    before = copy.deepcopy((source, speech, logic, scene, registry))
    ask = AsyncMock(return_value={"ops": [{"frame_uuid": scene["id"], "fields": {"кадры": source}}]})
    monkeypatch.setattr(nodes, "_ask_json", ask)
    monkeypatch.setattr(nodes, "_read_master", lambda *args: (
        "UUID={{UUID_СЦЕНЫ}}\nСЦЕНА={{СЦЕНА}}\nЛОГИКА={{ЛОГИКА}}"
    ))

    result = await nodes._plan_scene_shots(
        SimpleNamespace(id=4, data_dir=tmp_path), "shots", scene, speech, None, registry=registry, logic=logic,
    )

    ask.assert_awaited_once()
    _, node_key, prompt, accompany = ask.await_args.args
    assert node_key == "shots"
    for payload in (scene, logic):
        assert nodes._json(payload) in prompt
    for excluded in (speech, registry):
        assert nodes._json(excluded) not in prompt
    # Скриптовых приписок к промту больше нет: мастер-промт — единственный текст.
    assert accompany == ""
    assert logic_coverage_problems(result.kadry, logic) == []
    assert [reply for row in result.kadry for reply in row["реплики"]] == speech["реплики"]
    assert [row["реплики_ids"] for row in result.kadry] == [[1], [2]]
    assert [row["съемка"] for row in result.kadry] == [row["съемка"] for row in source]
    assert [row["пространство"] for row in result.kadry] == [row["пространство"] for row in source]
    assert (source, speech, logic, scene, registry) == before
