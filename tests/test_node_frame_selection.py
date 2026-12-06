"""Representative frame selection never treats absent precision as a mandatory pair."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema import direct_prompt_node as node
from app.services.plan_cinema import node_frame_selection as selection
from tests.test_direct_shot_prompts import TEMPLATE, data


def card_data():
    shot, attrs, characters, location = data()
    shot["действие"] = "Сын подошёл к отцу и слушает требование."
    card = __import__("app.services.plan_cinema.direct_shot_prompts", fromlist=["build_card"]).build_card(shot, attrs, characters, location, TEMPLATE, metadata_only=True)
    return card


def row_for(card, moment="конец"):
    phase = "end" if moment == "конец" else "start"
    state = card["image_prompt_v2"][phase]
    visual = "Показать лицо и плечи, сохраняя заданный ракурс и экранное место."
    return {"id": card["id"], "выбор": {"тип": "кадр", "момент": moment, "причина": "Один смысловой момент разговора.", "цитата": "Сын подошёл к отцу и слушает требование."},
            "визуальная_постановка": visual, "опоры_постановки": [state["shot_data"]["камера"]["фокус"]],
            "промт_картинки": "КАДР:\n" + visual + "\n" + node._prompt_basis(state, "frame")}


def test_legacy_selects_representative_end_as_one_frame_without_mutating_raw_or_candidates():
    card = card_data()
    before = copy.deepcopy(card)
    row = row_for(card)
    actual = selection.apply_selection(card, row)
    assert card == before
    assert actual["image_prompt_v2"]["end"] is None
    for key, expected in before["image_prompt_v2"]["end"].items():
        if key == "shot_data":
            assert all(actual["image_prompt_v2"]["start"][key][name] == value for name, value in expected.items())
        else:
            assert actual["image_prompt_v2"]["start"][key] == expected
    assert actual["image_prompt_v2"]["image_selection"]["source_phase"] == "end"
    assert actual["image_prompt_v2"]["image_selection"]["kind"] == "frame"
    assert "START" not in row["промт_картинки"] and "END" not in row["промт_картинки"]
    assert node._prompt_basis(actual["image_prompt_v2"]["start"], "frame").startswith("КАДР:")


@pytest.mark.parametrize("change", ["pair", "quote", "end_key", "anchor", "empty_visual", "wrong_role"])
def test_selection_fails_closed_on_unjustified_pair_wrong_evidence_or_incomplete_composition(change):
    card, row = card_data(), None
    row = row_for(card)
    if change == "pair":
        row["выбор"]["тип"] = "старт/конец"
    elif change == "quote":
        row["выбор"]["цитата"] = "Вымышленное важное начало."
    elif change == "end_key":
        row["промт_картинки_конец"] = ""
    elif change == "anchor":
        row["опоры_постановки"] = ["Мебель из паспорта, не подтверждённая направлением"]
    elif change == "empty_visual":
        row["визуальная_постановка"] = ""
    else:
        row["промт_картинки"] = row["промт_картинки"].replace("Ракурс субъекта горизонтальный:", "Предмет мебели:")
    with pytest.raises(ValueError):
        selection.apply_selection(card, row)


def test_visual_reserve_is_advice_but_final_prompt_limit_is_strict_without_truncation():
    card = card_data()
    row = row_for(card)
    previous = row["визуальная_постановка"]
    visual = "V" * 151
    row["визуальная_постановка"] = visual
    row["промт_картинки"] = row["промт_картинки"].replace(previous, visual)
    assert selection.apply_selection(card, row)["image_prompt_v2"]["image_selection"]["kind"] == "frame"
    row["визуальная_постановка"] = "V" * 5000
    row["промт_картинки"] = row["промт_картинки"].replace(visual, row["визуальная_постановка"])
    with pytest.raises(ValueError, match="ничего не обрезано"):
        selection.apply_selection(card, row)


def test_labelled_optics_anchor_is_valid_but_changed_role_is_rejected():
    card = card_data()
    row = row_for(card)
    optics = card["image_prompt_v2"]["end"]["shot_data"]["оптика_шота"]
    anchor = next(line for line in optics.splitlines() if line.startswith("План: "))
    row["опоры_постановки"] = [anchor]
    assert selection.apply_selection(card, row)["image_prompt_v2"]["image_selection"]["kind"] == "frame"
    row["опоры_постановки"] = [anchor.replace("План:", "Мебель:")]
    with pytest.raises(ValueError, match="Опоры постановки"):
        selection.apply_selection(card, row)


def test_selection_input_never_defaults_legacy_to_pair_and_explains_profile_semantics():
    card = card_data()
    value = node.prompt_input(card)
    assert value.get("точность") != "старт/конец"
    assert value["выбор_кадра"]["допустимые_типы"] == ["кадр"]
    assert value["выбор_кадра"]["кандидаты"]["конец"]["основа"].startswith("КАДР:")
    assert "профиль" in selection.SELECTION_INSTRUCTION.lower() and "анфас" in selection.SELECTION_INSTRUCTION


async def test_actual_node_publishes_one_representative_frame_with_authored_composition(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from app.services.plan_cinema import apply, nodes

    card = card_data()
    before = copy.deepcopy(card)
    row = row_for(card)
    frame = SimpleNamespace(id=1, uuid="scene", number=1, attrs={"кадры": [copy.deepcopy(card)]}, image_prompt="old")
    monkeypatch.delenv("PLAN_CINEMA_SCENES", raising=False)
    monkeypatch.delenv("PLAN_CINEMA_SHOT_IDS", raising=False)
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={}))
    monkeypatch.setattr(node, "compile_cards", Mock(return_value=([card], [card])))
    monkeypatch.setattr(node, "location_reference", Mock(return_value={"code": "f16"}))
    monkeypatch.setattr(node, "source_fingerprint", Mock(return_value=card["image_prompt_v2"]["source_fingerprint"]))
    monkeypatch.setattr(nodes, "_read_master", Mock(side_effect=AssertionError("Legacy master forbidden")))
    ask = AsyncMock(return_value={"кадры": [row]})
    monkeypatch.setattr(nodes, "_ask_json", ask)
    write = AsyncMock()
    monkeypatch.setattr(apply, "write_scene_attrs", write)
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    await node.run_prompts(session, SimpleNamespace(id=4), node_key="pk_prompts", max_attempts=1)
    request = ask.await_args.args[2]
    assert "верни следующий JSON целиком" not in request and "ДОСЛОВНО вся соответствующая основа" not in request
    assert "Выбери смысловой момент КАДРА" in request
    assert "ОТДЕЛЬНО ДЛЯ КАЖДОГО ИТОГОВОГО ПРОМПТА" in request
    assert "НЕ для всего JSON" in request and ">20000" in request
    assert "Вложенные обязательные фрагменты в основе уже есть, не дублируй" in request
    published = write.await_args.args[3]["кадры"][0]
    contract = published["image_prompt_v2"]
    assert contract["image_selection"]["source_phase"] == "end" and contract["end"] is None
    assert published["промт_картинки"].startswith("КАДР:") and published["промт_картинки_конец"] == ""
    assert row["визуальная_постановка"] in published["промт_картинки"]
    assert contract["start"]["visible_characters"] == before["image_prompt_v2"]["end"]["visible_characters"]
    assert card == before
    session.commit.assert_awaited_once()
