"""Explicit single-image Shots must not invent an END anywhere downstream."""
from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import direct_prompt_node as node
from app.services.plan_cinema import direct_shot_prompts as compiler
from app.services.plan_cinema import image_prompt_refs_v2 as refs
from tests.test_direct_shot_prompts import TEMPLATE, data


def single_data():
    shot, attrs, characters, location = data()
    shot["съемка"]["точность"] = "одна картинка"
    shot["съемка"].pop("конец", None)
    shot["съемка"].pop("изменения", None)
    attrs["кадры"] = [shot]
    shot["съемка"]["стык"].update(следующий=None, тип="конец сцены")
    shot["промт_картинки_конец"] = "STALE END"
    return shot, attrs, characters, location


def test_single_compiler_never_resolves_end_or_needs_final_state(monkeypatch):
    args = single_data()
    args[1].pop("конечное_состояние", None)
    original = copy.deepcopy(args)
    calls = []
    real = compiler.endpoint_shot

    def resolve(shot, attrs, state):
        calls.append(state)
        assert state == "начало", "Single shot attempted END resolution"
        return real(shot, attrs, state)

    monkeypatch.setattr(compiler, "endpoint_shot", resolve)
    value = compiler.build_card(*args, TEMPLATE)
    contract = value["image_prompt_v2"]
    assert contract["status"] == "ready", contract["reasons"]
    assert contract["start"]["prompt"] and contract["end"] is None
    assert value["промт_картинки_конец"] == ""
    assert calls == ["начало"] and args == original


@pytest.mark.asyncio
async def test_single_end_resolver_explicitly_rejects_without_loading_paid_references(monkeypatch):
    loader = AsyncMock(side_effect=AssertionError("No reference work for impossible END"))
    monkeypatch.setattr(refs, "_current_sources", loader)
    card = {"id": "S1-K1", "съемка": {"точность": "одна картинка"}, "image_prompt_v2": {
        "version": 2, "status": "ready", "reasons": [], "source_fingerprint": "fresh", "source_mode": "shots_direct_node_v1", "end": None}}
    with pytest.raises(refs.ImagePromptV2Error, match="END|конец|одна картинка"):
        await refs.resolve_card_refs(object(), SimpleNamespace(id=4), card, phase="end")
    loader.assert_not_awaited()


def test_node_single_input_and_output_contract_rejects_even_blank_unexpected_end():
    card = {"id": "S1-K1", "съемка": {"точность": "одна картинка"}, "image_prompt_v2": {
        "start": {"prompt": "Одно мгновение", "visible_characters": []}, "end": None}}
    value = node.prompt_input(card)
    assert "конец" not in value and "refs_end" not in value
    assert value["точность"] == "одна картинка"
    node.validate_prompt_row({"id": "S1-K1", "промт_картинки": "Only still"}, card)
    with pytest.raises(ValueError, match="END|конец"):
        node.validate_prompt_row({"id": "S1-K1", "промт_картинки": "Only still", "промт_картинки_конец": ""}, card)


def test_required_pair_preserves_actual_object_transfer_and_distinct_end():
    shot, attrs, characters, location = data()
    shot["съемка"]["точность"] = "старт/конец"
    shot["съемка"]["причина_пары"] = "Передача предмета: нужно различить наличие предмета в руке и освобождённую руку."
    shot["съемка"]["конец"]["фокус"] = "Освобождённая рука после передачи"
    shot["съемка"]["изменения"] = {"фокус": "Предмет передан, в конце рука пуста."}
    shot["пространство"]["state"]["c03"]["holding"] = ["p01"]
    attrs["кадры"][1]["пространство"]["changes"].append({"entity": "c03", "field": "holding", "from": ["p01"], "to": [], "action": "Передал предмет"})
    value = compiler.build_card(shot, attrs, characters, location, TEMPLATE)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    assert value["end"] is not None
    assert "держит: p01" in value["start"]["prompt"]
    assert "держит: ничего" in value["end"]["prompt"]
    assert "Освобождённая рука" in value["end"]["prompt"]
    node.validate_prompt_row({"id": shot["id"], "промт_картинки": node._prompt_basis(value["start"], "start"), "промт_картинки_конец": node._prompt_basis(value["end"], "end")}, {"image_prompt_v2": value})


def test_legacy_pair_still_requires_end():
    card = {"id": "S1-K1", "image_prompt_v2": {"start": {"prompt": "Before", "visible_characters": []}, "end": {"prompt": "After", "visible_characters": []}}}
    assert "конец" in node.prompt_input(card)
    with pytest.raises(ValueError, match="END|конец"):
        node.validate_prompt_row({"id": "S1-K1", "промт_картинки": "Only before"}, card)


@pytest.mark.asyncio
@pytest.mark.parametrize("unexpected_end", [False, True])
async def test_real_single_node_only_finalizes_start_and_rejects_model_invented_end(monkeypatch, tmp_path, unexpected_end):
    from unittest.mock import Mock

    from app.services.plan_cinema import apply, nodes

    raw, attrs, characters, location = single_data()
    compiled = compiler.build_card(raw, attrs, characters, location, TEMPLATE)
    assert compiled["image_prompt_v2"]["status"] == "ready"
    scene = SimpleNamespace(id=1, uuid="scene", number=1, attrs=attrs, image_prompt="old")
    monkeypatch.setenv("PLAN_CINEMA_SCENES", "1")
    monkeypatch.setenv("PLAN_CINEMA_SHOT_IDS", raw["id"])
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[scene]))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value=characters))
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={}))
    monkeypatch.setattr(node, "compile_cards", Mock(return_value=([compiled], [compiled])))
    monkeypatch.setattr(node, "location_reference", Mock(return_value=location))
    monkeypatch.setattr(nodes, "_resolve_style", lambda *_: ("Style", "TEXTURE_STYLE"))
    monkeypatch.setattr(nodes, "_read_master", lambda *_: "MASTER {{кадры}} {{состояние}}")
    state = compiled["image_prompt_v2"]["start"]
    visual = "Сохранять заданную крупность, ракурс лица и экранное положение."
    output = {"id": raw["id"], "выбор": {"тип": "кадр", "момент": "начало", "причина": "Один момент.", "цитата": raw["съемка"]["задача"]},
              "визуальная_постановка": visual, "опоры_постановки": [state["shot_data"]["камера"]["фокус"]],
              "промт_картинки": "КАДР:\n" + visual + "\n" + node._prompt_basis(state, "frame")}
    if unexpected_end:
        output["промт_картинки_конец"] = ""
    ask = AsyncMock(return_value={"кадры": [output]})
    monkeypatch.setattr(nodes, "_ask_json", ask)
    write = AsyncMock()
    monkeypatch.setattr(apply, "write_scene_attrs", write)
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "artifact.json"))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    project = SimpleNamespace(id=4)
    if unexpected_end:
        with pytest.raises(ValueError, match="END|конец"):
            await node.run_prompts(session, project, node_key="pk_prompts")
        write.assert_not_awaited()
        session.commit.assert_not_awaited()
        return
    result = await node.run_prompts(session, project, node_key="pk_prompts")
    assert isinstance(result, nodes.NodeResult)
    published = write.await_args.args[3]["кадры"][0]
    assert published["image_prompt_v2"]["end"] is None
    assert published["промт_картинки_конец"] == ""
    assert "TEXTURE_STYLE" not in published["промт_картинки"]
    assert "STALE END" not in ask.await_args.args[2]
    assert '"конец":' not in ask.await_args.args[2]
    session.commit.assert_awaited_once()
