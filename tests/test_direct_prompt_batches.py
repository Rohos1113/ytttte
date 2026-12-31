"""Per-shot size recovery, immutable diagnostics and unchanged-output resume."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.gpt_api import GptApiError
from app.services.plan_cinema import apply, locations_render, nodes
from app.services.plan_cinema import direct_prompt_node as node


@pytest.fixture
def harness(monkeypatch, tmp_path):
    cards = [{"id": f"S1-K{i}", "image_prompt": {"status": "ready", "source_fingerprint": f"fp{i}",
             "start": {"prompt": "source", "visible_characters": [], "required_text": []}, "end": None}}
             for i in range(1, 5)]
    frame = SimpleNamespace(id=1, uuid="scene", number=1, attrs={"кадры": copy.deepcopy(cards)}, image_prompt="")
    project = SimpleNamespace(id=5, data_dir=tmp_path, meta={})
    monkeypatch.delenv("PLAN_CINEMA_SCENES", raising=False)
    monkeypatch.delenv("PLAN_CINEMA_SHOT_IDS", raising=False)
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(locations_render, "load_locations", AsyncMock(return_value={}))
    monkeypatch.setattr(node, "compile_cards", lambda *_a, **_kw: ([], copy.deepcopy(cards)))
    monkeypatch.setattr(node, "location_reference", Mock(return_value={"code": "loc"}))
    monkeypatch.setattr(node, "source_fingerprint", lambda card, *_: card["image_prompt"]["source_fingerprint"])
    monkeypatch.setattr(apply, "write_scene_attrs", AsyncMock())
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    return project, frame, cards, session


async def test_typed_size_splits_whole_shots_and_caches_children(harness, monkeypatch):
    project, frame, cards, session = harness
    calls = []
    async def ask(_p, _n, request, _accompany):
        ids = [card["id"] for card in cards if '"id": "' + card["id"] + '"' in request]
        calls.append(ids)
        if len(ids) > 2:
            raise GptApiError("too long", context={"error_kind": "provider_response_too_long"})
        return {"кадры": [{"id": sid, "промт_картинки": "body"} for sid in ids]}
    monkeypatch.setattr(nodes, "_ask_json", ask)
    await node.run_prompts(session, project, node_key="prompts")
    assert calls == [["S1-K1", "S1-K2", "S1-K3", "S1-K4"], ["S1-K1", "S1-K2"], ["S1-K3", "S1-K4"]]
    merged = apply.write_scene_attrs.await_args.args[3]["кадры"]
    assert [row["id"] for row in merged] == [row["id"] for row in cards]
    calls.clear()
    await node.run_prompts(session, project, node_key="prompts")
    assert calls == []
    reports = [json.loads(path.read_text(encoding="utf-8")) for path in (project.data_dir / "excel_gpt_uploads/prompts/attempts").glob("*.json")]
    assert len(reports) == 3 and sum(row["accepted"] for row in reports) == 2
    assert reports[0]["request_sha256"] and all("response_chars" in row for row in reports)


async def test_true_filter_not_split_and_failure_report_written(harness, monkeypatch):
    project, _, _, session = harness
    ask = AsyncMock(side_effect=GptApiError("filtered", context={"error_kind": "provider_content_filter"}))
    monkeypatch.setattr(nodes, "_ask_json", ask)
    with pytest.raises(GptApiError):
        await node.run_prompts(session, project, node_key="prompts")
    assert ask.await_count == 1
    reports = list((project.data_dir / "excel_gpt_uploads/prompts/attempts").glob("*.json"))
    assert len(reports) == 1
    row = json.loads(reports[0].read_text(encoding="utf-8"))
    assert row["scene"] == 1 and row["errors"][0]["error_kind"] == "provider_content_filter"


def test_ready_skip_requires_same_fingerprint_and_actual_outputs():
    compiled = {"image_prompt": {"source_fingerprint": "same"}}
    original = {"промт_картинки": "complete", "image_prompt": {"source_fingerprint": "same", "status": "ready",
        "source_mode": node.SOURCE_MODE, "prompt_node": "prompts", "start": {"prompt": "complete", "required_text": ["complete"]}, "end": None}}
    assert node._accepted_unchanged(original, compiled, "prompts")
    original["промт_картинки"] = "wrong"
    assert not node._accepted_unchanged(original, compiled, "prompts")
    original["промт_картинки"] = "complete"
    compiled["image_prompt"]["source_fingerprint"] = "changed"
    assert not node._accepted_unchanged(original, compiled, "prompts")



def test_model_body_not_repaired_when_required_facts_missing():
    state = {"required_text": ["Места: у мойки"], "visible_characters": []}
    with pytest.raises(ValueError, match="опустил"):
        node.finalize("КАДР: модель пропустила обязательные места", state, {}, "")


def test_full_model_body_preserved_apart_from_declared_reference_suffix():
    body = "КАДР: авторская постановка. Места: у мойки."
    state = {"required_text": ["Места: у мойки"], "visible_characters": []}
    result = node.finalize(body, state, {}, "")
    assert result.startswith(body + "\n\nРефы:")
    assert result.count(body) == 1


def test_legacy_assembler_output_is_not_resumed_as_llm_authored():
    state = {"required_text": ["Места: у мойки"], "visible_characters": [],
             "shot_data": {"визуальная_постановка": "Крупно руки."}}
    body = "КАДР: один неподвижный момент, не монтаж и не коллаж.\nКрупно руки.\nМеста: у мойки"
    state["prompt"] = node.finalize(body, state, {}, "")
    original = {"промт_картинки": state["prompt"], "image_prompt": {
        "source_fingerprint": "same", "status": "ready", "source_mode": node.SOURCE_MODE,
        "prompt_node": "prompts", "image_selection": {"kind": "frame"}, "start": state, "end": None}}
    assert not node._accepted_unchanged(original, {"image_prompt": {"source_fingerprint": "same"}}, "prompts")


async def test_oversized_model_prompt_shortens_in_batch_without_regenerating_other_shots(harness, monkeypatch):
    project, frame, cards, session = harness
    calls = []
    async def ask(_project, _key, request, _accompanying):
        if request.startswith("СЕМАНТИЧЕСКОЕ"):
            calls.append("shorten")
            return {"body": "complete compact body"}
        if request.startswith("НЕЗАВИСИМАЯ"):
            calls.append("verify")
            return {"equivalent": True, "requirements": [], "issues": []}
        ids = [card["id"] for card in cards if '"id": "' + card["id"] + '"' in request]
        calls.append(ids)
        return {"кадры": [{"id": sid, "промт_картинки": "x" * 5000 if sid == "S1-K2" else "body " + sid} for sid in ids]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    await node.run_prompts(session, project, node_key="prompts")
    assert calls == [["S1-K1", "S1-K2", "S1-K3", "S1-K4"], "shorten", "verify"]
    merged = apply.write_scene_attrs.await_args.args[3]["кадры"]
    assert [card["id"] for card in merged] == [card["id"] for card in cards]
    assert all(len(card["промт_картинки"]) <= 4900 for card in merged)
    assert merged[1]["image_prompt"]["semantic_shortening"]["start"]["verified"] is True


async def test_pair_only_oversized_phase_is_semantically_rewritten(harness, monkeypatch):
    project, _frame, cards, session = harness
    cards[:] = cards[:1]
    required = "Полное исходное описание камеры. " * 170
    cards[0]["image_prompt"]["start"]["required_text"] = [required]
    cards[0]["image_prompt"]["end"] = {"prompt": "end source", "visible_characters": [], "required_text": []}
    asks = []

    async def ask(_project, _key, request, _accompanying):
        asks.append(request)
        if request.startswith("СЕМАНТИЧЕСКОЕ"):
            return {"body": "КАДР: полное описание камеры без повторов."}
        if request.startswith("НЕЗАВИСИМАЯ"):
            return {"equivalent": True, "requirements": [True], "issues": []}
        return {"кадры": [{"id": cards[0]["id"], "промт_картинки": "КАДР: " + required,
                           "промт_картинки_конец": "КОНЕЦ: полный конец."}]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    await node.run_prompts(session, project, node_key="prompts", max_attempts=1)
    merged = apply.write_scene_attrs.await_args.args[3]["кадры"][0]
    contract = merged["image_prompt"]
    assert list(contract["semantic_shortening"]) == ["start"]
    assert contract["start"]["required_text"] == [required]
    assert merged["промт_картинки_конец"].startswith("КОНЕЦ: полный конец.")
    assert len(asks) == 3
    assert node._accepted_unchanged(merged, cards[0], "prompts")
