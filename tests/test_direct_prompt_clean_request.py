"""Direct requests do not inherit legacy masters; every basis is preflighted before LLM."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import apply, nodes
from app.services.plan_cinema import direct_prompt_node as node


@pytest.mark.parametrize("oversized_second_scene", [False, True])
async def test_clean_direct_request_preflights_all_scenes_before_any_ask(monkeypatch, tmp_path, oversized_second_scene):
    frames, cards = [], []
    for index in (1, 2):
        raw = {"id": f"S{index}-K1", "съемка": {"точность": "одна картинка"}}
        frames.append(SimpleNamespace(id=index, uuid=f"scene{index}", number=index, attrs={"кадры": [raw]}, image_prompt="old"))
        required = [f"FULL WHO WHERE {index}", f"FULL POSES {index}", f"FULL EMOTIONS {index}", f"TASK {index}"]
        if index == 2 and oversized_second_scene:
            required.append("X" * 5000)
        state = {"prompt": "ALL SOURCE", "required_text": required, "visible_characters": []}
        cards.append({**raw, "image_prompt_v2": {"source_fingerprint": "fresh", "start": state, "end": None}})
    monkeypatch.delenv("PLAN_CINEMA_SCENES", raising=False)
    monkeypatch.delenv("PLAN_CINEMA_SHOT_IDS", raising=False)
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=frames))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={}))
    monkeypatch.setattr(node, "compile_cards", lambda _p, frame, *_args, **_kw: ([cards[frame.number - 1]], [cards[frame.number - 1]]))
    monkeypatch.setattr(node, "location_reference", Mock(return_value={"code": "f16"}))
    monkeypatch.setattr(node, "source_fingerprint", Mock(return_value="fresh"))
    legacy = Mock(return_value="LEGACY who_where не переноси {{стиль}}")
    monkeypatch.setattr(nodes, "_read_master", legacy)
    ask = AsyncMock(side_effect=[{"кадры": [{"id": card["id"], "промт_картинки": node._prompt_basis(card["image_prompt_v2"]["start"], "start")}]} for card in cards])
    monkeypatch.setattr(nodes, "_ask_json", ask)
    write = AsyncMock()
    monkeypatch.setattr(apply, "write_scene_attrs", write)
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    if oversized_second_scene:
        with pytest.raises(ValueError, match="ничего не обрезано"):
            await node.run_prompts(session, SimpleNamespace(id=4), node_key="pk_prompts")
        ask.assert_not_awaited()
        write.assert_not_awaited()
        session.commit.assert_not_awaited()
        return
    await node.run_prompts(session, SimpleNamespace(id=4), node_key="pk_prompts")
    legacy.assert_not_called()
    assert ask.await_count == 2
    for call, card in zip(ask.await_args_list, cards, strict=True):
        request = call.args[2]
        assert "LEGACY" not in request and "who_where не переноси" not in request
        assert node.DIRECT_MASTER in request
        assert nodes._json(node._prompt_basis(card["image_prompt_v2"]["start"], "start"))[1:-1] in request
        for fragment in card["image_prompt_v2"]["start"]["required_text"]:
            assert fragment in request
