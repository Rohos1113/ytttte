"""The source image owns geometry, never background surface appearance."""
from __future__ import annotations

import copy
from types import SimpleNamespace

from app.services.plan_cinema import backgrounds_render as render
from app.services.plan_cinema.background_sheets import expand_sheets
from app.services.plan_cinema.render_appearance import APPEARANCE_HEADING, background_appearance_block


def test_text_facts_are_complete_and_inputs_are_not_mutated():
    attrs = {"промт": "Steel corridor with sealed pressure doors.", "свет": "Artificial ceiling lights.",
             "время": "Ship time, no windows.", "описание": "Технический коридор."}
    before = copy.deepcopy(attrs)
    block = background_appearance_block(attrs)
    assert attrs == before
    assert "Steel corridor with sealed pressure doors." in block
    assert "Artificial ceiling lights." in block and "Ship time, no windows." in block
    # The Russian description repeats the same passport as the EN card: printing both
    # doubled the prompt (live 2026-11-29) without adding a fact.
    assert "Технический коридор." not in block
    assert "TEXT IS AUTHORITATIVE, NOT THE REFERENCE IMAGE" in block
    assert "no flat blockout" in block
    assert "impose daylight" in block
    # Without an EN card the Russian passport is the only source and must go in.
    ru_only = background_appearance_block({"описание": "Только русское описание локации."})
    assert "Только русское описание локации." in ru_only


def test_sheet_preserves_original_material_card_separately():
    attrs = {"background_plan_version": 2, "промт": "Real wooden table and lime plaster.",
             "свет": "Daylight through existing windows.", "виды": [
                 {"id": f"v{i:02d}", "промт": f"Accepted camera {i} with the fixed table."} for i in range(1, 6)]}
    before = copy.deepcopy(attrs)
    rows = expand_sheets({"f16": attrs})
    assert attrs == before
    assert len(rows) == 2
    for sheet in rows.values():
        assert sheet["appearance_source_prompt"] == attrs["промт"]
        block = background_appearance_block(sheet)
        assert attrs["промт"] in block
        assert "PANEL 1 (" not in block
        assert "Accepted camera" not in block


def test_full_sheet_prompt_states_its_own_location_and_camera_angles(monkeypatch):
    attrs = {"background_plan_version": 2, "location_topdown_required": True,
             "промт": "Brown wood and lime plaster.", "свет": "Window daylight.",
             "виды": [{"id": "v01", "камера": {"положение": "У южной стены", "высота": "1,55 м",
                                               "направление": "На север", "крупность": "Общий вид"},
                       "промт": "Fixed camera showing the table and doorway."}]}
    sheet = expand_sheets({"f16": attrs})["f16"]
    monkeypatch.setattr(render, "project_style", lambda p: ("selected", "STYLE: photographic.", "test"))
    monkeypatch.setattr(render, "_background_media_settings", lambda p: {
        "model_slug": "other-image", "aspect_slug": "16:9", "resolution_slug": "2K", "quality_slug": "medium"})
    from app.services.plan_cinema import background_reference
    monkeypatch.setattr(background_reference, "reference_info", lambda *args: {"ready": False, "stale": True})
    info = render.build_background_prompt(SimpleNamespace(meta={}), sheet)
    # Описание своей локации обязательно: без него все локации выходят одной
    # обобщённой комнатой по стилю (живой прогон 2026-11-29).
    assert "THE LOCATION (one fixed set, identical in all four panels" in info["prompt"]
    assert "Brown wood and lime plaster." in info["prompt"]
    # Правил «как читать образец» и блока материалов/света по-прежнему нет.
    assert APPEARANCE_HEADING not in info["prompt"]
    assert "Window daylight." not in info["prompt"]
    # Есть сетка, опора на референс, запрет двигать предметы и реальные ракурсы камеры.
    assert "2x2 grid of four equal panels" in info["prompt"]
    assert "reference image is the basis for all four angles" in info["prompt"]
    assert "Objects must NOT move" in info["prompt"]
    assert "camera position: У южной стены" in info["prompt"]
    assert "STYLE: photographic." in info["prompt"]
    assert info["preserve_prompt"] and not info["trimmed"]
    assert info["prompt"].count("PANEL 1 (top-left)") == 1
