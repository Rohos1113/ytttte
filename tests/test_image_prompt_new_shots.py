"""New Shots schema: flat string angle, effects, action, visible items."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema import assembled_prompt_node as node
from app.services.plan_cinema import direct_shot_prompts as direct
from app.services.plan_cinema.shot_endpoint_state import endpoint_shot
from tests.test_plan_cinema_prompts_v2 import TEMPLATE


def _world():
    state = {
        "c01": {"zone": "на настиле", "pose": "стоит", "facing": "на юг", "holding": [], "appearance": "c01", "visible": True},
        "c02": {"zone": "в глубине помоста", "pose": "стоит", "facing": "на юг", "holding": ["p01"], "appearance": "c02", "visible": True},
    }
    shot = {
        "id": "S1-K1",
        "действие": "Лоргар (c01) проходит по настилу к переднему краю помоста и останавливается лицом к площади. Несущие Слово (c02) остаются на месте.",
        "кто_где": "Лоргар (c01) — на настиле перед строем. Несущие Слово (c02) — рядами в северной части помоста. Толпа (c03) — на площади южнее; вне кадра.",
        "позы": "c01: стоит лицом на юг, обе руки опущены. c02: стоят лицом к площади, руки удерживают кадила p01. c03: стоят на коленях; вне кадра.",
        "эмоции": "c01 — сосредоточенность.",
        "предметы": ["p01"],
        "фон_код": "temple_square__platform",
        "пространство": {"state": copy.deepcopy(state), "changes": []},
        "съемка": {
            "точность": "одна картинка",
            "задача": "Показать подход Лоргара к краю, контакт стоп с настилом и выход вперёд относительно строя.",
            "движение": "Боковое сопровождение; камера движется вместе с шагами.",
            "стык": {"следующий": None, "тип": "конец сцены", "причина": "Конец проверки"},
            "начало": {
                "план": "общий", "ракурс": "снизу",
                "точка": "Над мощением юго-восточнее помоста",
                "высота": "На уровне пояса c01",
                "направление": "На северо-запад. Лоргар в левой половине кадра; доски под стопами видны внизу.",
                "фокус": "Лоргар, его стопы и доски под ними резкие",
                "видимые": [
                    {"код": "c01", "часть_тела": "Фигура в полный рост, обе руки и обе стопы.", "место_в_изображении": "Слева на среднем плане; контакт стоп не перекрыт."},
                    {"код": "c02", "часть_тела": "Шлемы, корпуса, руки и ноги ближайших фигур.", "место_в_изображении": "От центра вправо в глубине."},
                    {"код": "p01", "часть_тела": "Цепи и чаши кадил ближайших фигур.", "место_в_изображении": "В центре и справа в глубине, перед корпусами c02."},
                ],
            },
        },
        "эффекты": [
            {"тип": "контакт", "что": "Под стопой c01 доска прогибается и локально смещается.", "где": "Внизу кадра, под стопами c01."},
            {"тип": "дым", "что": "Из кадил поднимаются струи дыма.", "где": "В средней и правой частях кадра."},
        ],
    }
    attrs = {
        "кадры": [shot],
        "паспорт_локации": {"id": "temple_square", "description": "Помост перед храмом; два вида в одном референсе."},
        "начальное_состояние": copy.deepcopy(state),
        "конечное_состояние": copy.deepcopy(state),
        "предметы": ["кадила"],
    }
    characters = {
        "c01": {"id": "c01", "имя": "Лоргар"},
        "c02": {"id": "c02", "имя": "Несущие Слово"},
        "c03": {"id": "c03", "имя": "Толпа"},
    }
    location = {
        "code": "temple_square__platform", "location_id": "temple_square", "key": "full-ref",
        "sha256": "a" * 64, "path": "reference.png", "manifest": "reference.json", "ready": True,
        "prompt": "Full platform geometry", "layout": "two_views_9x16",
        "view_orientations": {"upper": "north", "lower": "south"},
        "instruction": "Использовать полный исходник; не воспроизводить панели.",
    }
    return shot, attrs, characters, location


def test_new_shot_compiles_and_assembles_effects_action_and_items():
    shot, attrs, characters, location = _world()
    card = direct.build_card(shot, attrs, characters, location, TEMPLATE)
    contract = card["image_prompt"]
    assert contract["status"] == "ready", contract["reasons"]
    assert "Ракурс: снизу" in contract["start"]["prompt"]
    assert any("контакт" in text for text in contract["start"]["required_text"])

    value = node.assemble_card(card, card)
    prompt = value["промт_картинки"]
    assert "Ракурс: снизу" in prompt
    assert "Ориентир — верхнее изображение." in prompt
    assert "Эффекты в кадре:" in prompt
    assert "контакт — Под стопой c01 доска прогибается" in prompt
    assert "дым — Из кадил поднимаются струи дыма" in prompt
    assert "Действие: Лоргар (c01) проходит по настилу" in prompt
    assert "Предметы в кадре:" in prompt
    assert "p01 кадила — экран В центре и справа в глубине" in prompt
    assert "Массовка: p01" not in prompt
    assert "Image 4 — предмет p01." in prompt
    assert "c03" not in prompt


def test_pair_effect_phases_and_string_angle_in_prompt():
    shot, attrs, characters, location = _world()
    shot["эффекты"].append(
        {"тип": "свет", "что": "При подъёме правой руки на наруче возникает солнечный блик.", "где": "Слева от лица c01."}
    )
    visible_ids = {"c01", "c02", "p01"}
    start = direct._effect_lines(shot, "начало", pair=True, characters=characters, visible_ids=visible_ids)
    end = direct._effect_lines(shot, "конец", pair=True, characters=characters, visible_ids=visible_ids)
    assert any("дым" in line for line in start) and any("контакт" in line for line in start)
    assert not any("свет" in line for line in start)
    assert any("свет" in line for line in end)

    state = {
        "required_text": [], "visible_characters": [],
        "location": location,
        "shot_data": {
            "камера": {"план": "средне-крупный", "ракурс": "снизу",
                       "точка": "Перед помостом", "высота": "На уровне груди",
                       "направление": "На северо-запад.", "фокус": "Лицо и наруч резкие"},
            "ориентация_локации": "ОРИЕНТАЦИЯ. На верхнем изображении взгляд на север. Ориентир — верхнее изображение.",
            "кто_где": "c01 — у края помоста.", "позы": "c01 — правая рука поднята.", "эмоции": "",
            "действие": "", "эффекты": ["- свет — блик на наруче."], "предметы_в_кадре": [],
        },
    }
    card = {"id": "S1-K2", "предметы": []}
    prompt = node._phase_prompt(card, state, phase="start", pair=True)
    assert "Ракурс: снизу" in prompt
    assert "Действие:" not in prompt
    assert "Эффекты в кадре:" in prompt


def test_action_keeps_group_gesture_with_off_frame_target():
    shot, attrs, characters, location = _world()
    characters = {"c03": {"id": "c03", "имя": "Толпа"}}
    state = {"c03": {"zone": "на коленях на площади", "pose": "стоит на коленях", "facing": "на север", "holding": [], "appearance": "c03", "visible": True}}
    shot.update(
        id="S1-K3",
        действие="Собравшиеся поднимают головы и протягивают руки к Лоргару: часть раскрывает ладони, часть вытягивает сцепленные пальцы; все остаются на коленях. На ткани у колен виден налипший слой пыли.",
        кто_где="Толпа (c03) — на коленях на площади.",
        позы="c03: стоит на коленях, руки на бёдрах.", эмоции="c03 — благоговение.",
        предметы=[], эффекты=[], пространство={"state": copy.deepcopy(state), "changes": []},
    )
    shot["съемка"]["начало"].update(
        план="средний до колен", ракурс="сверху", высота="Около полутора метров над мощением",
        направление="На юго-запад, вдоль рядов.",
        видимые=[{"код": "c03", "часть_тела": "Склонённые головы, корпуса, руки и колени.", "место_в_изображении": "В центре и справа на переднем плане."}],
    )
    attrs.update(кадры=[shot], начальное_состояние=copy.deepcopy(state), конечное_состояние=copy.deepcopy(state))
    card = direct.build_card(shot, attrs, characters, location, TEMPLATE)
    assert card["image_prompt"]["status"] == "ready", card["image_prompt"]["reasons"]
    prompt = node.assemble_card(card, card)["промт_картинки"]
    assert "Действие: Собравшиеся поднимают головы и протягивают руки к Лоргару" in prompt
    assert "часть вытягивает сцепленные пальцы" in prompt
    assert "c01" not in prompt


def test_absent_codes_in_camera_fields_are_removed_before_prompt():
    shot, attrs, _, location = _world()
    shot["съемка"]["начало"].update(
        точка="У ряда c03 и c01; c03 вне кадра.",
        направление="На север; c03 левее рамки, c01 в центре.",
    )
    card = direct.build_card(shot, attrs, {"c01": {"id": "c01", "имя": "Лоргар"}, "c02": {"id": "c02", "имя": "Несущие Слово"}}, location, TEMPLATE)
    assert card["image_prompt"]["status"] == "ready", card["image_prompt"]["reasons"]
    prompt = node.assemble_card(card, card)["промт_картинки"]
    assert "c03" not in prompt
    assert "Ракурс: снизу" in prompt


def test_prose_appearance_does_not_block_and_is_rendered_for_visible():
    shot, attrs, _, location = _world()
    shot["пространство"]["state"]["c01"]["appearance"] = "Хорус после ранения: кровь у повреждённого сочленения брони."
    attrs["начальное_состояние"] = copy.deepcopy(shot["пространство"]["state"])
    attrs["конечное_состояние"] = copy.deepcopy(shot["пространство"]["state"])
    card = direct.build_card(shot, attrs, {"c01": {"id": "c01", "имя": "Хорус"}, "c02": {"id": "c02", "имя": "Несущие Слово"}}, location, TEMPLATE)
    contract = card["image_prompt"]
    assert contract["status"] == "ready", contract["reasons"]
    prompt = node.assemble_card(card, card)["промт_картинки"]
    assert "Внешность и состояние в кадре:" in prompt
    assert "c01 — Хорус после ранения" in prompt
    assert "Image 2 — внешность c01." in prompt


def test_final_pair_end_accepts_terminal_equal_state_without_anchor():
    shot, attrs, _, _ = _world()
    shot["съемка"]["точность"] = "старт/конец"
    shot["съемка"]["конец"] = copy.deepcopy(shot["съемка"]["начало"])
    shot["съемка"]["причина_пары"] = "Проверка финальной пары"
    shot["съемка"]["изменения"] = {}
    shot["стык"] = {"следующий": None, "тип": "конец сцены", "причина": "Конец проверки"}
    state = copy.deepcopy(attrs["начальное_состояние"])
    attrs["конечное_состояние"] = state
    shot.pop("anchor", None)
    out = endpoint_shot(shot, attrs, "конец")
    assert out["пространство"]["state"] == state

    attrs["конечное_состояние"] = {"c01": {"zone": "иначе"}}
    with pytest.raises(ValueError, match="последний END"):
        endpoint_shot(shot, attrs, "конец")
