"""media-review must expose the real shot prompt, not an empty placeholder."""
import pytest

from types import SimpleNamespace

from app.web.routers.project_ops import _set_shot_prompt, _shot_phase_or_400
from app.web.routers.projects import _media_frame_label, _shot_card_prompt


def test_v2_start_prompt():
    card = {
        "image_prompt": {
            "start": {"prompt": "START PROMPT"},
            "end": {"prompt": "END PROMPT"},
        }
    }
    assert _shot_card_prompt(card, end=False) == "START PROMPT"
    assert _shot_card_prompt(card, end=True) == "END PROMPT"


def test_legacy_fallback():
    card = {"промт_картинки": "LEGACY START", "промт_картинки_конец": "LEGACY END"}
    assert _shot_card_prompt(card, end=False) == "LEGACY START"
    assert _shot_card_prompt(card, end=True) == "LEGACY END"


def test_missing_prompt_is_empty():
    assert _shot_card_prompt({"image_prompt": {"status": "ready"}}, end=False) == ""
    assert _shot_card_prompt(None, end=True) == ""


def test_save_edits_selected_prompt_phase_and_refreshes_required_text():
    card = {
        "image_prompt": {
            "start": {"prompt": "START", "required_text": ["keep"]},
            "end": {"prompt": "END"},
            "source_fingerprint": "source",
            "status": "ready",
        }
    }
    assert _set_shot_prompt(card, "EDITED START", end=False) == "image_prompt.start"
    assert card["image_prompt"]["start"]["prompt"] == "EDITED START"
    assert card["image_prompt"]["start"]["required_text"] == ["EDITED START"]
    assert card["image_prompt"]["end"]["prompt"] == "END"
    assert card["image_prompt"]["source_fingerprint"] == "source"

    assert _set_shot_prompt(card, "EDITED END", end=True) == "image_prompt.end"
    assert card["image_prompt"]["end"]["prompt"] == "EDITED END"
    assert card["image_prompt"]["end"]["required_text"] == ["EDITED END"]
    assert card["image_prompt"]["start"]["prompt"] == "EDITED START"
    assert card["image_prompt"]["start"]["required_text"] == ["EDITED START"]


def test_save_v2_prompt_preserves_code_suffix_and_syncs_legacy():
    from app.services.plan_cinema.prompt_blocks import prompt_suffix

    state = {
        "prompt": "OLD BODY",
        "visible_characters": [],
        "shot_data": {"reference_chain": {}},
    }
    card = {
        "id": "S1-K1",
        "image_prompt": {
            "status": "ready",
            "start": state,
            "end": {"prompt": "END", "visible_characters": [], "shot_data": {}},
            "source_fingerprint": "source",
        },
    }
    suffix = prompt_suffix(state, card)
    old_full = "OLD BODY\n" + suffix
    state["prompt"] = old_full

    assert _set_shot_prompt(card, "NEW BODY", end=False) == "image_prompt.start"
    new_full = "NEW BODY\n" + suffix
    assert card["image_prompt"]["start"]["prompt"] == new_full
    assert card["image_prompt"]["start"]["required_text"] == [
        line for line in new_full.splitlines() if line.strip()
    ]
    assert card["промт_картинки"] == new_full
    assert card["image_prompt"]["end"]["prompt"] == "END"

    # Пользователь вставил полный текст со старым хвостом — хвост не дублируется.
    _set_shot_prompt(card, "ANOTHER BODY\n" + suffix, end=False)
    assert card["image_prompt"]["start"]["prompt"] == "ANOTHER BODY\n" + suffix


def test_save_refreshes_required_text_for_edited_visibility():
    old_visibility = "В кадре видно: Фигура целиком."
    edited_visibility = (
        "В кадре видно видно спину, ноги полностью, торс не полностью, "
        "персонаж вошел и стоит спиной к камере"
    )
    end_state = {
        "prompt": old_visibility,
        "required_text": [old_visibility],
        "visible_characters": [],
        "shot_data": {},
    }
    card = {
        "id": "S2-K1",
        "image_prompt": {
            "status": "ready",
            "start": {"prompt": "START"},
            "end": end_state,
        },
    }
    assert _set_shot_prompt(card, edited_visibility, end=True) == "image_prompt.end"
    assert all(
        fragment in end_state["prompt"] for fragment in end_state["required_text"]
    )
    assert any(
        "видно видно спину" in fragment for fragment in end_state["required_text"]
    )
    assert not any(
        "Фигура целиком" in fragment for fragment in end_state["required_text"]
    )


def test_save_legacy_prompt_when_contract_absent():
    card = {"промт_картинки": "OLD"}
    assert _set_shot_prompt(card, "NEW", end=False) == "промт_картинки"
    assert card["промт_картинки"] == "NEW"
    assert _set_shot_prompt(card, "NEW END", end=True) == "промт_картинки_конец"
    assert card["промт_картинки_конец"] == "NEW END"


def test_save_end_prompt_missing_is_rejected():
    card = {
        "image_prompt": {
            "start": {"prompt": "START"},
            "end": None,
            "status": "ready",
        }
    }
    with pytest.raises(ValueError, match="нет end-промта"):
        _set_shot_prompt(card, "NEW END", end=True)


def test_shot_phase_accepts_end_suffix():
    assert _shot_phase_or_400("s1-k1") == ("S1-K1", False)
    assert _shot_phase_or_400("S1-K1-END") == ("S1-K1", True)


def test_media_frame_label_from_scene_shot_meta():
    frame = SimpleNamespace(number=1, attrs={"кадры": [{"id": "S1-K1"}, {"id": "S1-K2"}]})
    art = SimpleNamespace(meta={"shot": 1, "gen_id": "g"})
    assert _media_frame_label(frame, art) == "S1-K1"


def test_media_frame_label_from_shot_id_meta():
    frame = SimpleNamespace(number=2, attrs={})
    art = SimpleNamespace(meta={"shot_id": "S2-K3-END"})
    assert _media_frame_label(frame, art) == "S2-K3-END"


def test_media_frame_label_fallback_to_frame_number():
    frame = SimpleNamespace(number=7, attrs={"кадры": []})
    art = SimpleNamespace(meta={})
    assert _media_frame_label(frame, art) == "Кадр 7"
