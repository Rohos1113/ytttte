from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema.scene_chunks import (
    SceneChunkError,
    merge_chunk_replies,
    split_sentence_chunks,
)
from app.services.plan_scenes import parse_plan_reply


def scene(number=1, refs=None, place="каюта, ночь, лампа", **extra):
    return {
        "номер": number, "id_плана": refs or ["P1"], "место": place,
        "персонажи": ["Иван"], "предметы": ["ключ"],
        "событие": "Иван запирает дверь", "примечание": "Ключ у Ивана",
        "сцена": "Иван запирает дверь.", "сцена_вставка": False,
        "возврат_к_сцене": 0, "продолжение_фона": False, "кадров_макс": 0,
        **extra,
    }


def test_default_limit_and_lossless_more_than_4000():
    text = "Глава I\n\n" + "Иван запирает дверь. " * 500
    result = split_sentence_chunks(text)
    assert len(result) > 1
    assert "".join(result) == text
    assert all(len(chunk) <= 4000 for chunk in result)
    assert result[0].startswith("Глава I\n\nИван")
    assert all(chunk.rstrip().endswith(".") for chunk in result)


@pytest.mark.parametrize("sentence", [
    "А. С. Пушкин приехал в г. Москву.",
    "А.С. Пушкин купил 3.14 кг яблок.",
    "Он сверил рис. 2 и стр. 15 учебника.",
    "«Стой!» — крикнул Иван.",
    "— Стой! — Иван перекрыл выход.",
    "«Ты здесь?» — спросила мать.",
])
def test_initials_abbreviations_numbers_quotes_and_dialogue(sentence):
    text = sentence + "\n" + sentence
    chunks = split_sentence_chunks(text, len(sentence) + 1)
    assert len(chunks) == 2
    assert "".join(chunks) == text
    assert chunks[0].rstrip() == sentence
    assert chunks[1].lstrip() == sentence


@pytest.mark.parametrize("heading", ["Глава II", "Глава II.", "Пролог."])
def test_heading_stays_with_next_sentence(heading):
    text = f"Иван ушёл.\n\n{heading}\n\nМать закрыла дверь."
    chunks = split_sentence_chunks(text, 37)
    assert len(chunks) == 2
    assert "".join(chunks) == text
    assert f"{heading}\n\nМать закрыла дверь." in chunks[1]


def test_overlong_sentence_raises_without_cutting():
    with pytest.raises(SceneChunkError, match="длиннее лимита"):
        split_sentence_chunks("а" * 4000 + ".")


def test_empty_whitespace_and_invalid_limits():
    assert split_sentence_chunks("") == []
    assert split_sentence_chunks(" \n\t") == [" \n\t"]
    for limit in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            split_sentence_chunks("Текст.", limit)


def test_global_points_scene_numbering_return_mapping_and_no_mutation():
    chunks = [
        ([("P1", "Раз")], [scene(1), scene(2, place="двор, день")]),
        ([("P1", "Два"), ("P2", "Три")], [
            scene(1, place="трюм, ночь"),
            scene(2, ["P2"], place="палуба, ночь", сцена_вставка=True, кадров_макс=2),
            scene(3, ["P2"], place="трюм, ночь", возврат_к_сцене=1, продолжение_фона=True),
        ]),
    ]
    before = copy.deepcopy(chunks)
    points, scenes = merge_chunk_replies(chunks)
    assert points == [("P1", "Раз"), ("P2", "Два"), ("P3", "Три")]
    assert [s["номер"] for s in scenes] == [1, 2, 3, 4, 5]
    assert scenes[-1]["возврат_к_сцене"] == 3
    assert scenes[-1]["id_плана"] == ["P3"]
    assert chunks == before


def test_merge_same_place_boundary_lists_and_text_and_remap_merged_target():
    a = scene(1, marker="kept")
    b = scene(1, персонажи=["Иван", "Мать"], предметы=["письмо"], marker="kept")
    returned = scene(3, place="каюта, ночь", возврат_к_сцене=1, продолжение_фона=True)
    points, scenes = merge_chunk_replies([
        ([("P1", "А")], [a]),
        ([("P1", "Б")], [b, scene(2, place="двор, ночь", сцена_вставка=True), returned]),
    ])
    assert len(points) == 2
    assert len(scenes) == 3
    assert scenes[0]["id_плана"] == ["P1", "P2"]
    assert scenes[0]["персонажи"] == ["Иван", "Мать"]
    assert scenes[0]["предметы"] == ["ключ", "письмо"]
    for key in ("сцена", "событие", "примечание"):
        assert "\n" in scenes[0][key]
    assert scenes[0]["marker"] == "kept"
    assert scenes[-1]["возврат_к_сцене"] == 1


@pytest.mark.parametrize("second", [
    scene(place="каюта, день"),
    scene(place="палуба, ночь"),
    scene(сцена_вставка=True),
    scene(возврат_к_сцене=1),
    scene(продолжение_фона=True),
    scene(marker="different"),
])
def test_no_join_time_change_insert_return_unknown_metadata(second):
    _, scenes = merge_chunk_replies([([("P1", "Раз")], [scene(1), {**second, "номер": 2}])])
    assert len(scenes) == 2


def test_unknown_point_or_return_and_duplicate_ids_rejected():
    cases = [
        [scene(refs=["P2"])],
        [scene(возврат_к_сцене=99)],
        [scene(1), scene(1)],
    ]
    for scenes in cases:
        with pytest.raises(SceneChunkError):
            merge_chunk_replies([([("P1", "Раз")], scenes)])


def test_full_card_parser_compatible():
    import json

    points, scenes = merge_chunk_replies([([("P1", "Раз")], [scene()])])
    payload = {"пункты": [{"код": code, "текст": text} for code, text in points], "сцены": scenes}
    parsed_points, parsed_scenes = parse_plan_reply(json.dumps(payload), require_card=True)
    assert parsed_points == points
    assert parsed_scenes[0]["персонажи"] == ["Иван"]


def test_local_budgets_reset_when_merged_and_scene_numbers_have_no_gaps():
    points, scenes = merge_chunk_replies([
        ([("P1", "А")], [scene(7, кадров_макс=8), scene(9, place="палуба, ночь")]),
        ([("P1", "Б"), ("P2", "В")], [
            scene(12, place="палуба, ночь", кадров_макс=9),
            scene(22, ["P2"], place="сгоревшая каюта, ночь"),
        ]),
    ])
    assert [s["номер"] for s in scenes] == [1, 2, 3]
    assert [code for code, _ in points] == ["P1", "P2", "P3"]
    assert scenes[1]["кадров_макс"] == 0
    assert scenes[1]["id_плана"] == ["P1", "P2"]
    assert len(set(code for code, _ in points)) == len(points)


def test_duplicate_points_within_chunk_rejected():
    with pytest.raises(SceneChunkError, match="duplicate point"):
        merge_chunk_replies([([("P1", "Раз"), ("P1", "Два")], [scene()])])


@pytest.mark.parametrize("gap", [
    "На следующий день отец помогает собрать вещи.",
    "Утром следующего дня отец помогает собрать вещи.",
    "Через два часа Иван возвращается.",
    "Спустя три дня Иван возвращается.",
    "Назавтра отец помогает собрать вещи.",
    "После сна Аделфус чувствует толчок в плечо.",
    "Аделфус просыпается от толчка Геннэдиуса.",
    "Аделфус проснулся и открыл глаза.",
    "Пробуждение Аделфуса сопровождается окриком.",
])
def test_temporal_gap_in_referenced_point_blocks_same_day_merge(gap):
    replies = [
        ([("P1", "Иван получает письмо")], [scene(1)]),
        ([("P1", gap)], [scene(1)]),
    ]
    original = copy.deepcopy(replies)
    points, scenes = merge_chunk_replies(replies)
    assert len(scenes) == 2
    assert [s["номер"] for s in scenes] == [1, 2]
    assert scenes[1]["id_плана"] == ["P2"]
    assert points[1] == ("P2", gap)
    assert replies == original


@pytest.mark.parametrize("key", ["сцена", "событие", "примечание"])
def test_temporal_gap_in_card_blocks_join(key):
    _, scenes = merge_chunk_replies([
        ([("P1", "Первое"), ("P2", "Второе")], [
            scene(1), scene(2, ["P2"], **{key: "На следующий день отец собирает вещи."}),
        ]),
    ])
    assert len(scenes) == 2
