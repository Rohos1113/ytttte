"""Offline deterministic compiler tests: no application/database/model fixtures."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from app.services.plan_cinema import image_prompts_v2 as compiler
from app.services.plan_cinema.shot_camera import camera_plan_from_attrs


def accept_background_revision(data):
    key = camera_plan_from_attrs(data[1])["source_key"]
    data[1]["постановка_фонов"]["camera_source_key"] = key
    data[3]["f17"]["camera_source_keys"] = [key]


TEMPLATE = "\n".join(
    "{{" + key + "}}"
    for key in ("кадр_id", "состояние", "камера", "цель", "пространство", "персонажи", "фон", "референсы")
)


def sources():
    shot = {
        "id": "S17-K15",
        "порядок": 15,
        "действие": "Аделфус c03 нажимает на спуск",
        "кто_где": "Аделфус c03, внешность c12, на третьем месте",
        "пространство": {"state": {
            "c03": {"zone": "на третьем месте", "pose": "стоит", "facing": "к мишени", "holding": [], "appearance": "c12", "visible": True},
            "c13": {"zone": "у стены", "pose": "стоит", "facing": "к столу", "holding": [], "appearance": "c13", "visible": True},
        }, "changes": []},
        "anchor": True,
        "промт_картинки": "OLD STYLE",
        "фон_код": "",
    }
    endpoint = {
        "положение": "у направляющей",
        "высота": "уровень мишени",
        "цель": "мишень",
        "видимые_персонажи": [],
        "видимое_пространство": "лоток и направляющая",
    }
    camera = {
        "shot_id": shot["id"],
        "крупность": "КРУПНЫЙ",
        "ракурс": {"горизонтальный": "фронт", "вертикальный": "прямо", "показ": "мишень"},
        "камера_начало": copy.deepcopy(endpoint),
        "камера_конец": copy.deepcopy(endpoint),
        "движение": {"тип": "удержание позиции", "начало": "MUST_NOT_INCLUDE_MOVEMENT"},
    }
    binding = {
        "shot_id": shot["id"],
        "начало": "v07",
        "конец": "v08",
        "путь": [],
        "переход": [],
        "обоснование": "принято",
    }
    views = [
        {
            "id": f"v{i:02d}",
            "название": f"вид {i}",
            "состояние": f"состояние {i}",
            "описание": f"направляющая и лоток, вариант {i}",
            "промт": "ACCEPTED EMPTY VIEW",
            "камера": {
                "положение": "у стены",
                "высота": "1 м",
                "направление": "к мишени",
                "крупность": "крупно",
            },
        }
        for i in range(1, 12)
    ]
    attrs = {
        "кадры": [shot],
        "паспорт_локации": {"id": "range"},
        "постановка_камеры": {"version": 2, "source_key": "camera-key", "шоты": [camera]},
        "постановка_фонов": {
            "version": 2,
            "фон": "f17",
            "location_id": "range",
            "source_key": "bg-key",
            "шоты": [binding],
        },
    }
    characters = {
        "c03": {"id": "c03", "имя": "Аделфус"},
        "c12": {"id": "c12", "имя": "Аделфус — новая одежда"},
        "c13": {"id": "c13", "имя": "Нерм"},
    }
    backgrounds = {
        "f17": {
            "id": "f17",
            "background_plan_version": 2,
            "location_id": "range",
            "source_key": "bg-key",
            "виды": views,
            "покрытие": [copy.deepcopy(binding)],
        }
    }
    shot["съемка"] = {"задача": "Observe", "начало": {"план": "крупный", "ракурс": copy.deepcopy(camera["ракурс"]),
        "точка": "у направляющей", "высота": "уровень мишени", "направление": "мишень", "фокус": "мишень в резкости", "видимые": []},
        "конец": {"план": "крупный", "ракурс": copy.deepcopy(camera["ракурс"]), "точка": "у направляющей", "высота": "уровень мишени",
                  "направление": "мишень", "фокус": "мишень в резкости", "видимые": []},
        "движение": "удержание позиции", "стык": {"следующий": None, "тип": "конец сцены", "причина": "Observe"}}
    for state in ("начало", "конец"):
        shot["съемка"][state]["ракурс"] = {"горизонтальный": "спереди", "вертикальный": "на уровне объекта", "показ": "прямой обзор"}
    attrs["конечное_состояние"] = copy.deepcopy(shot["пространство"]["state"])
    data = shot, attrs, characters, backgrounds
    accept_background_revision(data)
    return data


def build(data):
    return compiler.build_card(*data, TEMPLATE)


def test_s17_k15_empty_visible_cast_does_not_recover_people_from_action_or_state():
    card = build(sources())
    value = card["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    for endpoint in (value["start"], value["end"]):
        assert endpoint["visible_characters"] == []
        assert "тени или отражения" in endpoint["prompt"]
        assert (
            "Аделфус" not in endpoint["prompt"]
            and "c03" not in endpoint["prompt"]
            and "c12" not in endpoint["prompt"]
        )
        assert "MUST_NOT_INCLUDE_MOVEMENT" not in endpoint["prompt"]
        assert "OLD STYLE" not in endpoint["prompt"] and "35" not in endpoint["prompt"]
    assert value["start"]["background"]["view_id"] == "v07"
    assert value["end"]["background"]["view_id"] == "v08"
    assert "СТАРТ" in card["промт_картинки"]
    assert "КОНЕЦ" in card["промт_картинки_конец"]


def test_appearance_replaces_identity_in_all_output_text_and_refs():
    data = sources()
    camera = data[0]["съемка"]
    for state in ("начало", "конец"):
        camera[state]["видимые"] = [
            {"код": "c03", "место_в_изображении": "c03 на экране слева", "часть_тела": "только кисть c03"}
        ]
        camera[state]["направление"] = "кисть c03"
    accept_background_revision(data)
    card = build(data)
    assert card["image_prompt_v2"]["status"] == "ready"
    for state in ("start", "end"):
        endpoint = card["image_prompt_v2"][state]
        assert "c03" not in endpoint["prompt"]
        assert "c12" in endpoint["prompt"]
        assert endpoint["visible_characters"] == [
            {"code": "c12", "position": "c12 на экране слева", "visibility": "только кисть c12"}
        ]
    assert card["пространство"]["state"]["c03"]["appearance"] == "c12"


def test_multiple_people_and_parts_are_preserved_without_side_recalculation():
    data = sources()
    endpoint = data[0]["съемка"]["начало"]
    endpoint["видимые"] = [
        {"код": "c03", "место_в_изображении": "справа у края", "часть_тела": "затылок и плечо"},
        {"код": "c13", "место_в_изображении": "в глубине слева", "часть_тела": "по пояс"},
    ]
    data[0]["кто_где"] += ". Нерм (c13) у стены"
    accept_background_revision(data)
    card = build(data)
    value = card["image_prompt_v2"]["start"]
    assert [v["code"] for v in value["visible_characters"]] == ["c12", "c13"]
    assert "справа у края" in value["prompt"] and "затылок и плечо" in value["prompt"]
    assert card["image_prompt_v2"]["end"]["visible_characters"] == []


@pytest.mark.parametrize(
    "change,reason",
    [
        (
            lambda d: d[0]["съемка"]["начало"].pop("видимые"),
            "неверные поля endpoint",
        ),
        (lambda d: d[1]["постановка_фонов"].pop("camera_source_key"), "source_key"),
        (lambda d: d[3]["f17"].update(source_key="stale"), "stale"),
        (lambda d: d[3].clear(), "фон f17"),
        (lambda d: d[1]["паспорт_локации"].update(id="wrong"), "паспорт"),
        (lambda d: d[1]["постановка_фонов"]["шоты"][0].update(начало="v99"), "покрытие"),
    ],
)
def test_invalid_sources_block_and_clear_legacy_prompts(change, reason):
    data = sources()
    change(data)
    card = build(data)
    assert card["image_prompt_v2"]["status"] == "blocked"
    assert reason in card["image_prompt_v2"]["reasons"][0]
    assert card["промт_картинки"] == "" and card["промт_картинки_конец"] == ""


def test_v09_uses_third_sheet_and_v11_never_selects_padding_panel_four():
    data = sources()
    for binding in (data[1]["постановка_фонов"]["шоты"][0], data[3]["f17"]["покрытие"][0]):
        binding.update(начало="v09", конец="v11")
    contract = build(data)["image_prompt_v2"]
    assert contract["status"] == "ready"
    assert contract["start"]["background"] == {
        "background_code": "f17",
        "location_id": "range",
        "source_key": "bg-key",
        "view_id": "v09",
        "sheet_code": "f17-s03",
        "panel": 1,
        "position": "top-left",
    }
    assert contract["end"]["background"]["panel"] == 3


@pytest.mark.parametrize(
    "layout", ["split-screen", "split_screen", "две панели одновременно", "двухпанельная композиция"]
)
def test_explicit_split_screen_is_accounted_for_but_not_renderable(layout):
    data = sources()
    data[0]["layout"] = layout
    value = build(data)
    assert value["image_prompt_v2"]["status"] == "skipped_unsupported_layout"
    assert value["промт_картинки"] == ""


def test_depth_and_start_end_and_neighbouring_shots_are_not_split_screen():
    data = sources()
    data[0]["композиция"] = (
        "персонаж на переднем плане, дверь на заднем плане; начало и конец шота, затем два соседних кадра"
    )
    assert build(data)["image_prompt_v2"]["status"] == "ready"


def test_length_limit_blocks_without_silent_fact_truncation():
    data = sources()
    data[0]["съемка"]["начало"]["фокус"] = "FACT " * 1200
    accept_background_revision(data)
    value = build(data)
    assert value["image_prompt_v2"]["status"] == "blocked"
    assert "не обрезаны" in value["image_prompt_v2"]["reasons"][0]


def test_template_cannot_drop_required_facts_or_add_unknown_variables():
    data = sources()
    for template in ("{{кадр_id}}", TEMPLATE + " {{стиль}}"):
        card = compiler.build_card(*data, template)
        assert card["image_prompt_v2"]["status"] == "blocked"


def test_inputs_unchanged_and_fingerprint_survives_publication_and_style_changes():
    data = sources()
    original = copy.deepcopy(data)
    card = build(data)
    assert data == original
    before = compiler.source_fingerprint(*data)
    assert compiler.source_fingerprint(card, *data[1:]) == before
    card["стиль"] = "DO_NOT_READ"
    data[1]["стиль"] = "DO_NOT_READ"
    assert compiler.source_fingerprint(card, *data[1:]) == before
    data[0]["съемка"]["начало"]["направление"] = "другой предмет"
    assert compiler.source_fingerprint(card, *data[1:]) != before


def test_all_252_shots_are_reported_in_order_and_not_reduced_to_k1():
    shot, attrs, chars, bgs = sources()
    scenes = []
    bgs["f17"]["покрытие"] = []
    for number in range(1, 19):
        scene_attrs = copy.deepcopy(attrs)
        scene_attrs["кадры"] = []
        scene_attrs["постановка_камеры"]["шоты"] = []
        scene_attrs["постановка_фонов"]["шоты"] = []
        for index in range(1, 15):
            sid = f"S{number}-K{index}"
            scene_attrs["кадры"].append({**copy.deepcopy(shot), "id": sid})
            scene_attrs["кадры"][-1]["съемка"]["стык"].update(следующий=f"S{number}-K{index+1}" if index < 14 else None, тип="склейка" if index < 14 else "конец сцены")
            scene_attrs["постановка_камеры"]["шоты"].append(
                {**copy.deepcopy(attrs["постановка_камеры"]["шоты"][0]), "shot_id": sid}
            )
            binding = {**copy.deepcopy(attrs["постановка_фонов"]["шоты"][0]), "shot_id": sid}
            scene_attrs["постановка_фонов"]["шоты"].append(binding)
            bgs["f17"]["покрытие"].append(copy.deepcopy(binding))
        key = camera_plan_from_attrs(scene_attrs)["source_key"]
        scene_attrs["постановка_фонов"]["camera_source_key"] = key
        bgs["f17"]["camera_source_keys"].append(key)
        scenes.append(SimpleNamespace(uuid=f"scene-{number}", number=number, attrs=scene_attrs))
    before = copy.deepcopy([s.attrs for s in scenes])
    result = compiler.build_project(scenes, chars, bgs, TEMPLATE)
    assert result["counts"] == {"ready": 252, "blocked": 0, "skipped": 0}
    assert result["status"] == "ready"
    assert [[c["id"] for c in entry["cards"]] for entry in result["entries"]] == [
        [s["id"] for s in a["кадры"]] for a in before
    ]
    assert [s.attrs for s in scenes] == before
    assert compiler.fingerprint_sources(scenes, chars, bgs, TEMPLATE) == result["source_fingerprint"]


@pytest.mark.parametrize(
    "field,text",
    [
        ("фокус", "Геннэдиус c13 остаётся за левой границей обзора."),
        ("фокус", "На столе видна ранее оставленная повестка Нерма c13."),
        ("направление", "Аделфус c03, реагирующий на голос корабельной связи c13."),
        ("направление", "Аделфус c03; затем подходящий к входу Нерм c13."),
    ],
)
def test_known_context_does_not_add_people_or_block_the_shot(field, text):
    data = sources()
    start = data[0]["съемка"]["начало"]
    start["видимые"] = [{"код": "c03", "место_в_изображении": "слева", "часть_тела": "по пояс"}]
    start[field] = text
    accept_background_revision(data)
    value = build(data)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    state = value["start"]
    assert [person["code"] for person in state["visible_characters"]] == ["c12"]
    assert "c03" not in state["prompt"]
    assert "c13 (внекадровое упоминание; человека не изображать)" in state["prompt"]
    assert any("c13" in row["codes"] for row in state["context_mentions"])
    assert "референсы" in state["prompt"]


def test_empty_cast_with_offscreen_context_remains_empty():
    data = sources()
    data[0]["съемка"]["начало"]["направление"] = (
        "Освободившийся дверной проём; Аделфус c03 уже вне видимости."
    )
    accept_background_revision(data)
    contract = build(data)["image_prompt_v2"]
    assert contract["status"] == "ready", contract["reasons"]
    assert contract["start"]["visible_characters"] == []
    assert "Референсы персонажей не использовать" in contract["start"]["prompt"]
    assert "c03" not in contract["start"]["prompt"]


def test_unknown_context_code_still_blocks():
    data = sources()
    data[0]["съемка"]["начало"]["фокус"] = (
        "c99 находится вне кадра."
    )
    accept_background_revision(data)
    contract = build(data)["image_prompt_v2"]
    assert contract["status"] == "blocked"
    assert "неизвестные коды" in contract["reasons"][0]


def test_literal_template_codes_cannot_bypass_final_guard_or_appearance():
    data = sources()
    camera = data[0]["съемка"]
    for state in ("начало", "конец"):
        camera[state]["видимые"] = [
            {"код": "c03", "место_в_изображении": "слева", "часть_тела": "по пояс"}
        ]
    accept_background_revision(data)
    ready = compiler.build_card(*data, TEMPLATE + " c03")["image_prompt_v2"]
    assert ready["status"] == "ready"
    assert "c03" not in ready["start"]["prompt"]
    assert ready["start"]["prompt"].endswith("c12")
    for literal in ("c99", "c13"):
        blocked = compiler.build_card(*data, TEMPLATE + " " + literal)["image_prompt_v2"]
        assert blocked["status"] == "blocked"


def test_duplicate_ids_are_blocked_not_silently_merged():
    _, attrs, chars, bgs = sources()
    attrs["кадры"].append(copy.deepcopy(attrs["кадры"][0]))
    result = compiler.build_project(
        [SimpleNamespace(uuid="scene", number=17, attrs=attrs)], chars, bgs, TEMPLATE
    )
    assert result["counts"] == {"ready": 0, "blocked": 2, "skipped": 0}
    assert result["status"] == "blocked"
