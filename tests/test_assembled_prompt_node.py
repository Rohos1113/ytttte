import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.node_progress import progress_path, track_node_progress
from app.services.plan_cinema import apply, locations_render, nodes
from app.services.plan_cinema import assembled_prompt_node as node


def card_data(pair=False):
    state = {
        "required_text": [],
        "visible_characters": [{"code": "c01", "position": "справа и по центру",
                                "visibility": "голова, корпус, обе руки"}],
        "location": {"code": "loc_test", "layout": "two_views_9x16",
                     "view_orientations": {"upper": "north", "lower": "south"}},
        "shot_data": {
            "positive_frame_only": True,
            "задача": "Показать прополку у грядки.",
            "кто_где": "Амира (c01) — у западного края грядки.",
            "позы": "Амира (c01) — на коленях, руки у земли.",
            "эмоции": "Сосредоточенность.",
            "камера": {"план": "средний до колен", "точка": "над полосой травы",
                       "высота": "1 м над землёй", "фокус": "лицо и руки",
                       "направление": "На север, к Амире. Слева трава, справа земля.",
                       "ракурс": {"горизонтальный": "спереди слева три четверти",
                                  "вертикальный": "сверху под углом", "показ": "прямой обзор"}},
            "ориентация_локации": "ОРИЕНТАЦИЯ. На верхнем изображении взгляд на север. "
                                  "Ориентир — верхнее изображение.",
        },
    }
    return {"id": "S1-K1", "действие": "Прополка грядки.",
            "image_prompt": {"status": "ready", "source_fingerprint": "same",
                                "start": state, "end": state.copy() if pair else None}}


def test_single_shot_builds_one_ordered_prompt_with_chosen_view():
    value = node.assemble_card(card_data(), card_data())
    prompt = value["промт_картинки"]
    assert value["промт_картинки_конец"] == ""
    assert value["image_prompt"]["image_selection"] == {"kind": "frame", "source_phase": "start"}
    # Порядок блоков из правил пользователя.
    order = ["Исходная локация", "КАМЕРА ШОТА", "Главный объект", "Положение объекта на экране",
             "Положение в локации", "Позы", "Эмоции", "ближние края и диагонали"]
    positions = [prompt.find(item) for item in order]
    assert all(pos >= 0 for pos in positions), positions
    assert positions == sorted(positions)
    # Явно выбран верхний вид и нет стиля.
    assert "Ориентир — верхнее изображение." in prompt
    assert "Без текста, сеток и панелей." in prompt


def test_pair_builds_two_prompts_for_one_shot():
    card = card_data(pair=True)
    original = {"image_prompt": {"image_selection": {"kind": "pair", "source_phase": "both"}}}
    value = node.assemble_card(card, original)
    assert value["промт_картинки"].startswith("ШОТ S1-K1 — НАЧАЛО")
    assert value["промт_картинки_конец"].startswith("ШОТ S1-K1 — КОНЕЦ")
    assert value["image_prompt"]["image_selection"] == {"kind": "pair", "source_phase": "both"}


def test_missing_location_view_is_not_guessed():
    card = card_data()
    card["image_prompt"]["start"]["shot_data"]["ориентация_локации"] = ""
    card["image_prompt"]["start"]["location"].pop("view_orientations")
    with pytest.raises(ValueError, match="ориентации"):
        node.assemble_card(card, card)


def test_oversize_is_rejected_without_truncation():
    card = card_data()
    card["image_prompt"]["start"]["shot_data"]["кто_где"] = "ф" * 4900
    with pytest.raises(ValueError, match="4900"):
        node.assemble_card(card, card)


def test_no_duplicate_camera_or_orientation_blocks():
    prompt = node.assemble_card(card_data(), card_data())["промт_картинки"]
    assert prompt.count("Точка:") == 1
    assert prompt.count("Ориентир") == 1
    assert prompt.count("На север, к Амире") == 1


@pytest.mark.asyncio
async def test_runner_rebuilds_saved_values_without_asking_model(monkeypatch, tmp_path):
    card = card_data()
    frame = SimpleNamespace(id=1, uuid="scene", number=1,
                            attrs={"кадры": [{"id": "saved", "промт_картинки": "keep"}, {"id": "S1-K1"}]},
                            image_prompt="keep")
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(locations_render, "load_locations", AsyncMock(return_value={}))
    monkeypatch.setattr(node, "compile_cards", Mock(return_value=([], [card])))
    monkeypatch.setattr(node, "location_reference", Mock(return_value={}))
    monkeypatch.setattr(node, "source_fingerprint", Mock(return_value="same"))
    ask = AsyncMock(side_effect=AssertionError("No model calls"))
    monkeypatch.setattr(nodes, "_ask_json", ask)
    write = AsyncMock()
    monkeypatch.setattr(apply, "write_scene_attrs", write)
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    await node.run_prompts(session, SimpleNamespace(id=5, data_dir=str(tmp_path)),
                           node_key="n_excel_gpt_pk_prompts_v2")
    ask.assert_not_called()
    assert write.call_args.args[3]["кадры"][0] == {"id": "saved", "промт_картинки": "keep"}
    assert write.call_args.args[3]["кадры"][1]["промт_картинки"]
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_runner_reports_progress_by_shots(monkeypatch, tmp_path):
    frames = [
        SimpleNamespace(id=1, uuid="s1", number=1, attrs={"кадры": [{"id": "S1-K1"}]}, image_prompt=""),
        SimpleNamespace(id=2, uuid="s2", number=2, attrs={"кадры": [{"id": "S2-K1"}]}, image_prompt=""),
    ]
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=frames))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(locations_render, "load_locations", AsyncMock(return_value={}))

    def build_card(project, frame, characters, locations, template, pending, **kwargs):
        card = card_data()
        card["id"] = pending[0]
        return [], [card]

    monkeypatch.setattr(node, "compile_cards", Mock(side_effect=build_card))
    monkeypatch.setattr(node, "location_reference", Mock(return_value={}))
    monkeypatch.setattr(node, "source_fingerprint", Mock(return_value="same"))
    monkeypatch.setattr(apply, "write_scene_attrs", AsyncMock())
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))

    project = SimpleNamespace(id=6, data_dir=str(tmp_path))
    node_key = "n_excel_gpt_pk_prompts_v2"
    seen = []

    async def capture_progress():
        payload = json.loads(progress_path(project, node_key).read_text(encoding="utf-8"))
        seen.append(payload["progress"])

    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock(side_effect=capture_progress))
    with track_node_progress(project, node_key):
        await node.run_prompts(session, project, node_key=node_key)

    payload = json.loads(progress_path(project, node_key).read_text(encoding="utf-8"))
    assert seen == [0, 50]
    assert payload["total"] == 2
    assert payload["done"] == 2
    assert payload["progress"] == 99
    assert payload["complete"] is False
    assert set(payload["fractions"]) == {"shot:1:S1-K1", "shot:2:S2-K1"}
