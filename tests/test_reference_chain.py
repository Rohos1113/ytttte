"""Same-scene reference chain: side matching, notes, and code-owned blocks."""
from __future__ import annotations

import copy

from app.services.plan_cinema.assembled_prompt_node import assemble_card
from app.services.plan_cinema.prompt_blocks import (
    BACKGROUND_LOCK,
    PREVIOUS_NOTE,
    PREVIOUS_NOTE_OPPOSITE,
    START_NOTE,
    prompt_body,
    prompt_suffix,
)
from app.services.plan_cinema.reference_chain import build_scene_chain
from tests.test_assembled_prompt_node import card_data


def _pair_card(shot_id: str, start_direction: str, end_direction: str) -> dict:
    card = card_data(pair=True)
    card["id"] = shot_id
    # card_data(pair=True) shares one nested state between phases; the chain
    # tests need independent START/END cameras.
    card["image_prompt"]["end"] = copy.deepcopy(card["image_prompt"]["start"])
    for phase, direction in (("start", start_direction), ("end", end_direction)):
        card["image_prompt"][phase]["shot_data"]["камера"]["направление"] = direction
        card["image_prompt"][phase]["location"] = {
            "code": "loc_test", "layout": "two_views_9x16",
            "view_orientations": {"upper": "north", "lower": "south"},
        }
    return card


def test_chain_selects_nearest_previous_same_side():
    cards = [
        _pair_card("S1-K1", "На восток", "На восток"),
        _pair_card("S1-K2", "На север", "На север"),
        _pair_card("S1-K3", "На восток", "На восток"),
    ]
    chain = build_scene_chain(cards)

    assert chain[("S1-K1", "start")]["previous"] is None
    assert chain[("S1-K1", "end")]["start_fixed"] is True
    assert chain[("S1-K1", "end")]["previous"] == {
        "name": "S1-K1 START", "shot_id": "S1-K1", "phase": "start",
    }
    assert chain[("S1-K2", "start")]["previous"] is None
    assert chain[("S1-K2", "end")]["previous"]["name"] == "S1-K2 START"
    # START of K3 is the first east frame after K1 END; it is a plain previous
    # reference, not the START-background lock.
    assert chain[("S1-K3", "start")]["start_fixed"] is False
    assert chain[("S1-K3", "start")]["previous"] == {
        "name": "S1-K1 END", "shot_id": "S1-K1", "phase": "end",
    }
    assert chain[("S1-K3", "end")]["previous"]["name"] == "S1-K3 START"


def test_chain_does_not_attach_own_start_when_end_side_differs():
    cards = [
        _pair_card("S1-K1", "На север", "На север"),
        _pair_card("S1-K2", "На восток", "На север"),
    ]
    chain = build_scene_chain(cards)
    assert chain[("S1-K2", "end")]["start_fixed"] is False
    # END looks north, so it chains to the nearest north frame (K1 END),
    # not to its own east-facing START.
    assert chain[("S1-K2", "end")]["previous"] == {
        "name": "S1-K1 END", "shot_id": "S1-K1", "phase": "end",
    }
    assert chain[("S1-K2", "start")]["previous"] is None


def test_chain_inherits_leading_side_for_small_direction_offset():
    cards = [
        _pair_card("S1-K1", "На север с небольшим отклонением к востоку",
                   "На север с небольшим отклонением к востоку"),
        _pair_card("S1-K2", "На север с небольшим отклонением к востоку",
                   "На север с небольшим отклонением к востоку"),
        _pair_card("S1-K3", "На восток с небольшим отклонением к югу",
                   "На восток с небольшим отклонением к югу"),
    ]
    chain = build_scene_chain(cards)
    assert chain[("S1-K1", "start")]["side"] == "north"
    assert chain[("S1-K1", "end")]["start_fixed"] is True
    assert chain[("S1-K2", "start")]["previous"]["name"] == "S1-K1 END"
    assert chain[("S1-K2", "start")]["start_fixed"] is False
    assert chain[("S1-K3", "start")]["side"] == "east"
    assert chain[("S1-K3", "end")]["start_fixed"] is True


def test_chain_matches_nearest_previous_on_same_axis_at_180_degrees():
    cards = [
        _pair_card("S1-K1", "На север", "На север"),
        _pair_card("S1-K2", "На восток", "На восток"),
        _pair_card("S1-K3", "На юг", "На юг"),
    ]
    chain = build_scene_chain(cards)
    k3 = chain[("S1-K3", "start")]
    assert k3["side"] == "south"
    # K1 END is the nearest previous frame on the north-south axis; the east
    # frame K2 is skipped because it is on a different axis.
    assert k3["previous"] == {"name": "S1-K1 END", "shot_id": "S1-K1", "phase": "end"}
    assert k3["relation"] == "opposite"
    assert k3["start_fixed"] is False


def test_chain_matches_own_start_at_180_without_background_lock():
    card = _pair_card("S1-K1", "На север", "На юг")
    chain = build_scene_chain([card])
    end = chain[("S1-K1", "end")]
    assert end["previous"] == {"name": "S1-K1 START", "shot_id": "S1-K1", "phase": "start"}
    assert end["relation"] == "opposite"
    assert end["start_fixed"] is False


def test_assembled_prompt_opposite_side_does_not_copy_background():
    cards = [
        _pair_card("S1-K1", "На север", "На север"),
        _pair_card("S1-K2", "На юг", "На юг"),
    ]
    chain = build_scene_chain(cards)
    cards[1]["image_prompt"]["start"]["shot_data"]["reference_chain"] = chain[("S1-K2", "start")]
    value = assemble_card(cards[1], cards[1])
    prompt = value["промт_картинки"]
    assert PREVIOUS_NOTE_OPPOSITE.format(name="S1-K1 END") in prompt
    assert PREVIOUS_NOTE.format(name="S1-K1 END") not in prompt
    assert "референс S1-K1 END (прошлый кадр той же сцены с обратной стороны оси (±180°), фон не копировать)." in prompt
    assert START_NOTE.format(name="S1-K1 END") not in prompt


def test_chain_does_not_guess_missing_side():
    card = _pair_card("S1-K1", "В сторону", "В сторону")
    chain = build_scene_chain([card])
    assert chain[("S1-K1", "start")]["side"] is None
    assert chain[("S1-K1", "start")]["previous"] is None
    assert chain[("S1-K1", "end")]["previous"] is None
    assert chain[("S1-K1", "end")]["start_fixed"] is False


def test_assembled_prompt_keeps_background_and_adds_start_previous_notes():
    card = _pair_card("S1-K1", "На север", "На север")
    chain = build_scene_chain([card])
    card["image_prompt"]["end"]["shot_data"]["reference_chain"] = chain[("S1-K1", "end")]
    value = assemble_card(card, card)

    start = value["промт_картинки"]
    end = value["промт_картинки_конец"]
    assert BACKGROUND_LOCK in start
    assert START_NOTE.format(name="S1-K1 START") not in start
    assert PREVIOUS_NOTE.format(name="S1-K1 START") not in start
    assert "референс S1-K1 START" not in start

    assert end.endswith(prompt_suffix(value["image_prompt"]["end"], value))
    assert "детали фона; все элементы локации зафиксированы." in end
    assert "Но может поворачивать только камеру относительно фона." in end
    assert START_NOTE.format(name="S1-K1 START") in end
    assert PREVIOUS_NOTE.format(name="S1-K1 START") in end
    assert "Image 3 — референс S1-K1 START (старт этого шота; прошлый кадр той же стороны)." in end
    body = prompt_body(end, value["image_prompt"]["end"], value)
    assert body is not None and "Рефы:" not in body


def test_assembled_prompt_previous_frame_for_later_frame_without_start_note():
    cards = [
        _pair_card("S1-K1", "На восток", "На восток"),
        _pair_card("S1-K2", "На север", "На север"),
        _pair_card("S1-K3", "На восток", "На восток"),
    ]
    chain = build_scene_chain(cards)
    assert chain[("S1-K3", "start")]["previous"]["name"] == "S1-K1 END"
    cards[2]["image_prompt"]["start"]["shot_data"]["reference_chain"] = chain[("S1-K3", "start")]
    value = assemble_card(cards[2], cards[2])
    prompt = value["промт_картинки"]
    assert START_NOTE.format(name="S1-K1 END") not in prompt
    assert PREVIOUS_NOTE.format(name="S1-K1 END") in prompt
    assert "референс S1-K1 END (прошлый кадр той же стороны)" in prompt
    assert BACKGROUND_LOCK in prompt


def test_prompt_body_rejects_legacy_prompt_without_blocks():
    card = card_data()
    assert prompt_body("Старый промт без блоков.", card["image_prompt"]["start"], card) is None


def test_reference_name_stable_for_single_image():
    card = card_data(pair=False)
    card["image_prompt"]["start"]["shot_data"]["камера"]["направление"] = "На север"
    card["image_prompt"]["start"]["location"] = {
        "code": "loc_test", "layout": "two_views_9x16",
        "view_orientations": {"upper": "north", "lower": "south"},
    }
    chain = build_scene_chain([card])
    assert chain[("S1-K1", "start")]["previous"] is None
