"""The actual Prompt Images node routes current filming to direct LLM service."""
from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import nodes


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [nodes._run_prompts, nodes._run_prompts_v2])
@pytest.mark.parametrize("filming", [{"начало": {}, "конец": {}}, {}, None])
async def test_actual_prompt_node_routes_current_filming_before_background_dependencies(monkeypatch, filming, handler):
    result = nodes.NodeResult(reply_text="Direct LLM accepted", meta_patch={"direct": True})
    service = ModuleType("app.services.plan_cinema.direct_prompt_node")
    service.run_prompts = AsyncMock(return_value=result)
    monkeypatch.setitem(sys.modules, service.__name__, service)
    scene = SimpleNamespace(uuid="scene", number=1, attrs={"кадры": [{"id": "S1-K1", "съемка": filming}]})
    forbidden = Mock(side_effect=AssertionError("legacy BG/style/panel path must not run"))
    apply = SimpleNamespace(load_scenes=AsyncMock(return_value=[scene]), load_backgrounds=forbidden, load_characters=forbidden)
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_shot_panels", forbidden)
    monkeypatch.setattr(nodes, "_resolve_style", forbidden)
    session, project = object(), SimpleNamespace(id=4)
    actual = await handler(session, project, node_key="pk_prompts")
    assert actual is result
    service.run_prompts.assert_awaited_once_with(session, project, node_key="pk_prompts")
    forbidden.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [nodes._run_prompts, nodes._run_prompts_v2])
async def test_invalid_direct_service_does_not_fall_back_to_legacy_backgrounds(monkeypatch, handler):
    service = ModuleType("app.services.plan_cinema.direct_prompt_node")
    service.run_prompts = AsyncMock(side_effect=ValueError("Missing current filming endpoints"))
    monkeypatch.setitem(sys.modules, service.__name__, service)
    scene = SimpleNamespace(uuid="scene", attrs={"кадры": [{"id": "S1-K1", "съемка": {}}]})
    forbidden = Mock(side_effect=AssertionError("legacy fallback forbidden"))
    monkeypatch.setattr(nodes, "_apply", lambda: SimpleNamespace(load_scenes=AsyncMock(return_value=[scene]), load_backgrounds=forbidden, load_characters=forbidden))
    with pytest.raises(ValueError, match="Missing current filming"):
        await handler(object(), SimpleNamespace(id=4), node_key="pk_prompts")
    forbidden.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("handler,node_key", [(nodes._run_prompts, "pk_prompts"), (nodes._run_prompts_v2, "n_excel_gpt_pk_prompts_v2")])
@pytest.mark.parametrize("stale", [False, True])
async def test_real_service_master_selected_four_freshness_and_preserve_others(monkeypatch, tmp_path, stale, handler, node_key):
    import copy

    from app.services.plan_cinema import apply
    from app.services.plan_cinema import direct_prompt_node as direct

    raw = [{"id": f"S1-K{i}", "съемка": {"начало": {"точка": "Точная камера у двери"}}, "raw": i} for i in range(1, 9)]
    scene = SimpleNamespace(id=10, uuid="scene1", number=1, attrs={"кадры": raw, "паспорт_локации": {"id": "home"}}, image_prompt="old")
    other_scene = SimpleNamespace(id=20, uuid="scene2", number=2, attrs={"кадры": [{"id": "S2-K1", "съемка": {}}]})
    wanted = [f"S1-K{i}" for i in range(1, 5)]
    monkeypatch.setenv("PLAN_CINEMA_SCENES", "1")
    monkeypatch.setenv("PLAN_CINEMA_SHOT_IDS", ",".join(wanted))
    selected = []
    for card in raw[:4]:
        item = copy.deepcopy(card)
        item["image_prompt_v2"] = {"version": 2, "source_mode": "shots_direct_v1", "source_fingerprint": "fresh", "start": {"prompt": "Точная камера у двери; START; у стола", "visible_characters": [{"code": "c03"}]}, "end": {"prompt": "END; у окна", "visible_characters": []}}
        selected.append(item)
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[scene, other_scene]))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={"c03": {"id": "c03"}}))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={}))
    compile_mock = Mock(return_value=({}, selected))
    monkeypatch.setattr(direct, "compile_cards", compile_mock)
    monkeypatch.setattr(direct, "location_reference", Mock(return_value={"code": "f16", "layout": "two_views_9x16", "instruction": "Полный источник"}))
    monkeypatch.setattr(direct, "source_fingerprint", lambda *_: "stale" if stale else "fresh")
    monkeypatch.setattr(nodes, "_resolve_style", Mock(side_effect=AssertionError("Style resolution forbidden")))
    monkeypatch.setattr(nodes, "_compact_style", Mock(side_effect=AssertionError("Style compaction forbidden")))
    monkeypatch.setattr(nodes, "_read_master", Mock(side_effect=AssertionError("Legacy master forbidden")))
    monkeypatch.setattr(nodes, "_shot_panels", Mock(side_effect=AssertionError("Legacy panel projection forbidden")))
    response = {"кадры": [{"id": sid, "промт_картинки": f"START {sid}: точная камера у двери", "промт_картинки_конец": f"END {sid}: у окна"} for sid in wanted]}
    ask = AsyncMock(return_value=response)
    monkeypatch.setattr(nodes, "_ask_json", ask)
    written = AsyncMock()
    monkeypatch.setattr(apply, "write_scene_attrs", written)
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "artifact.json"))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    project = SimpleNamespace(id=4)
    if stale:
        with pytest.raises(ValueError, match="изменились"):
            await handler(session, project, node_key=node_key)
        written.assert_not_awaited()
        session.commit.assert_not_awaited()
        return
    result = await handler(session, project, node_key=node_key)
    assert isinstance(result, nodes.NodeResult) and "4 шотов" in result.reply_text
    assert ask.await_count == 1
    request = ask.await_args.args[2]
    assert direct.DIRECT_MASTER in request and "MASTER_REAL" not in request and "Точная камера у двери" in request
    assert "{{" not in request and "S1-K5" not in request and "S2-K1" not in request
    assert "Отдельная нода Фоны не используется" in request
    assert "Сохрани полностью кто_где, позы, эмоции, задачу" in request
    assert "3600" not in request and "СТИЛЬ: фактура и свет" not in request
    assert compile_mock.call_args.args[-1] == wanted
    assert written.await_count == 1
    merged = written.await_args.args[3]["кадры"]
    assert merged[4:] == raw[4:]
    for card in merged[:4]:
        assert card["image_prompt_v2"]["source_mode"] == "shots_direct_node_v1"
        for field in ("промт_картинки", "промт_картинки_конец"):
            prompt = card[field]
            assert len(prompt) <= 4900
            assert "СТИЛЬ: фактура и свет" not in prompt
            assert prompt.count("Image 1") == 1
    assert "Image 2 — внешность c03" in merged[0]["промт_картинки"]
    assert "Image 2" not in merged[0]["промт_картинки_конец"]
    session.commit.assert_awaited_once()
