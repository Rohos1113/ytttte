"""Final prompt contract tests: no model, network, or live DB."""
from __future__ import annotations

import pytest

from app.services.plan_cinema.direct_prompt_node import LIMIT, finalize


def state(codes=("c12", "c03")):
    return {"visible_characters": [{"code": code, "position": f"pos-{code}", "visibility": f"вид-{code}"} for code in codes]}


def test_finalize_adds_location_then_appearance_refs_no_style_and_lock_once():
    result = finalize("BODY", state(), {"предметы": ["p01", "i02"]}, "STYLE")
    assert len(result) <= LIMIT
    assert result.index("Image 1") < result.index("Image 2") < result.index("Image 3") < result.index("Image 4")
    assert "Image 2 — внешность c12." in result
    assert "Image 3 — внешность c03." in result
    assert "Image 4 — предмет p01." in result
    assert "Image 5 — предмет i02." in result
    assert "STYLE" not in result
    assert result.count("Без текста, сеток и панелей.") == 1
    assert "Без новых людей" not in result
    assert result.count("Image 1 — локация целиком, не камера/кадрирование.") == 1


def test_finalize_marks_opposite_side_reference_without_background_copy():
    s = state()
    s["shot_data"] = {"reference_chain": {
        "side": "south",
        "start_fixed": False,
        "relation": "opposite",
        "previous": {"name": "S1-K1 END", "shot_id": "S1-K1", "phase": "end"},
    }}
    result = finalize("BODY", s, {"id": "S1-K2", "предметы": []}, "STYLE")
    assert ("референс S1-K1 END (прошлый кадр той же сцены с обратной стороны оси "
            "(±180°), фон не копировать).") in result


def test_finalize_preserves_body_exactly_and_does_not_trim():
    body = "BODY with exact placement, height and world state"
    result = finalize(body, state(), {}, "STYLE")
    assert result.startswith(body + "\n\n")
    assert body in result


@pytest.mark.parametrize("length", [LIMIT, LIMIT + 1, LIMIT * 2])
def test_finalize_rejects_over_limit_instead_of_trimming(length):
    with pytest.raises(ValueError, match="ничего не обрезано"):
        finalize("x" * length, state(), {}, "STYLE")


@pytest.mark.parametrize("body", [None, 42, "", "   "])
def test_finalize_requires_llm_body(body):
    with pytest.raises(ValueError, match="полный промпт"):
        finalize(body, state(), {}, "STYLE")


@pytest.mark.parametrize("codes", [(), ("c12",), ("c12", "c03")])
def test_reference_numbers_follow_visible_appearances_then_items(codes):
    result = finalize("BODY", state(codes), {"предметы": ["p01"]}, "STYLE")
    for index, code in enumerate(codes, 2):
        assert f"Image {index} — внешность {code}." in result
    assert f"Image {len(codes) + 2} — предмет p01." in result


def test_finalize_accepts_exact_total_4900():
    overhead = len(finalize("x", state(), {}, "STYLE")) - 1
    result = finalize("x" * (LIMIT - overhead), state(), {}, "STYLE")
    assert len(result) == LIMIT
    with pytest.raises(ValueError, match="ничего не обрезано"):
        finalize("x" * (LIMIT - overhead + 1), state(), {}, "STYLE")


async def test_actual_llm_branch_only_four_selected_preserves_raw_and_other_cards(monkeypatch, tmp_path):
    import copy
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from app.services.plan_cinema import apply, nodes
    from app.services.plan_cinema import direct_prompt_node as module

    ids = [f"S1-K{i}" for i in range(1, 5)]
    raw = [{"id": f"S1-K{i}", "действие": "original", "съемка": {"source": i}, "пространство": {"state": {}}} for i in range(1, 6)]
    before = copy.deepcopy(raw)
    frame = SimpleNamespace(id=374, uuid="scene", number=1, attrs={"кадры": raw}, image_prompt="old")
    selected = copy.deepcopy(raw[:4])
    for card in selected:
        card["image_prompt"] = {"source_fingerprint": "fresh", "start": {**state(), "prompt": "source START"}, "end": {**state(), "prompt": "source END"}}
    monkeypatch.setenv("PLAN_CINEMA_SCENES", "1")
    monkeypatch.setenv("PLAN_CINEMA_SHOT_IDS", ",".join(ids))
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={}))
    write = AsyncMock()
    monkeypatch.setattr(apply, "write_scene_attrs", write)
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))
    compiler = Mock(return_value=([], selected))
    monkeypatch.setattr(module, "compile_cards", compiler)
    monkeypatch.setattr(module, "location_reference", Mock(return_value={"code": "f16"}))
    monkeypatch.setattr(module, "source_fingerprint", Mock(return_value="fresh"))
    monkeypatch.setattr(nodes, "_resolve_style", Mock(return_value=("style", "STYLE")))
    monkeypatch.setattr(nodes, "_compact_style", lambda text, *_: text)
    monkeypatch.setattr(nodes, "_read_master", Mock(return_value="MASTER"))
    monkeypatch.setattr(nodes, "_render", Mock(return_value="MASTER"))
    monkeypatch.setattr(nodes, "_scene_dict", lambda *_: {})
    ask = AsyncMock(return_value={"кадры": [{"id": sid, "промт_картинки": "LLM START", "промт_картинки_конец": "LLM END"} for sid in ids]})
    monkeypatch.setattr(nodes, "_ask_json", ask)
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    await module.run_prompts(session, SimpleNamespace(data_dir=tmp_path, meta={}), node_key="actual-prompts-node")
    ask.assert_awaited_once()
    assert compiler.call_args.args[-1] == ids
    merged = write.await_args.args[3]["кадры"]
    assert merged[4] == before[4]
    for old_card, new in zip(before[:4], merged[:4], strict=True):
        for key in ("действие", "съемка", "пространство"):
            assert new[key] == old_card[key]
        assert new["image_prompt"]["source_mode"] == module.SOURCE_MODE
        assert new["image_prompt"]["prompt_node"] == "actual-prompts-node"
        assert "STYLE" not in new["промт_картинки"]
        assert new["промт_картинки"].startswith("LLM START")
    session.commit.assert_awaited_once()
