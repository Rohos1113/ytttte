import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import node_groups as groups


def test_actual_group_is_discovered_and_preserves_safe_configuration():
    group = groups.all_groups()["actual_cinema_mode"]
    assert group.title == "актуальный кинорежим"
    assert len(group.nodes) == 19 and len(group.internal_edges) == 16
    raw = json.loads(Path("node_groups/actual_cinema_mode.json").read_text(encoding="utf-8"))
    assert groups._group_to_dict(group)["nodes"] == raw["nodes"]
    assert group.project_meta["source_mode"] == "plan"
    assert all("result" not in (node.node_config or {}) for node in group.nodes)
    assert any(node.node_config.get("promptSlots") for node in group.nodes if node.node_config)
    assert any(node.media_options.get("aspectRatio") for node in group.nodes if node.media_options)


@pytest.mark.asyncio
async def test_actual_group_imports_all_nodes_and_only_original_edges(monkeypatch):
    group = groups.all_groups()["actual_cinema_mode"]
    project = SimpleNamespace(id=0, meta={"canvas_graph": {"workflow_id": 1, "nodes": [], "edges": [], "saved_at": "2026-12-07T00:00:00Z"}})
    session = SimpleNamespace(flush=AsyncMock(), commit=AsyncMock())
    monkeypatch.setattr(groups, "sync_run_snapshot_from_canvas_graph", AsyncMock())
    await groups.insert_node_group(session, project, group.group_id)
    graph = project.meta["canvas_graph"]
    assert len(graph["nodes"]) == 19 and len(graph["edges"]) == 16
    byid = {n["id"]: n for n in graph["nodes"]}
    for node in group.nodes:
        actual = byid[node.preferred_id]
        assert actual["position"] == {"x": node.dx, "y": node.dy}
        expected_config = dict(node.node_config or {})
        if node.prompt_texts is not None:
            expected_config["promptTexts"] = node.prompt_texts
        assert actual["data"].get("config") == expected_config
        if node.prompt_texts:
            assert project.meta["custom_prompts"][actual["id"]] == node.prompt_texts
        assert actual["data"].get("modelId") == node.model_id
        for key, value in (node.media_options or {}).items():
            assert actual["data"][key] == value
    assert {(e["source"], e["target"], e["data"]["kind"]) for e in graph["edges"]} == set(group.internal_edges)


@pytest.mark.asyncio
async def test_canvas_export_keeps_canonical_config_and_fractional_positions(monkeypatch):
    captured = {}
    monkeypatch.setattr(groups, "save_custom_group", lambda raw: captured.update(raw))
    monkeypatch.setattr(groups, "unique_group_id", lambda value: value)
    from app.services import node_group_portability
    monkeypatch.setattr(node_group_portability, "portable_group_payload", lambda project, raw: raw)
    nodes = [
        {"id": "a", "type": "excel_gpt", "position": {"x": 0.123456789, "y": 1.987654321},
         "data": {"config": {"promptSlots": {"main": "chosen"}, "modelId": "canonical"}, "modelId": "legacy", "lastReply": "PRIVATE"}},
        {"id": "b", "type": "locations", "position": {"x": 12.123456789, "y": 3.987654321}, "data": {}},
    ]
    project = SimpleNamespace(meta={"canvas_graph": {"workflow_id": 1, "nodes": nodes, "edges": []}})
    await groups.group_from_canvas(None, project, ["a", "b"], title="sample")
    assert captured["nodes"][0]["node_config"] == nodes[0]["data"]["config"]
    assert captured["nodes"][1]["dx"] == 12.123456789 - 0.123456789
    assert captured["nodes"][0]["dy"] == 1.987654321 - ((1.987654321 + 3.987654321) / 2)
    assert "PRIVATE" not in json.dumps(captured)


@pytest.mark.asyncio
async def test_portable_prompts_and_checks_follow_imported_ids(monkeypatch):
    raw_text = "  Реальный промт {{ТЕМА}}\n\nKeep exact trailing spaces.  \n"
    raw = {"group_id": "portable_test", "title": "portable", "category": "planning",
           "default_after_type": "plan", "nodes": [{"local_key": "source", "preferred_id": "taken",
           "node_type": "excel_gpt", "dx": 0.123456789, "dy": 0.987654321,
           "node_config": {"promptSlots": {"main": "old-library-name"}},
           "prompt_texts": {"main": raw_text, "check": "Exact check\n"},
           "prompt_assets": [{"step": "excel_gpt", "name": "old-library-name", "text": raw_text,
                              "sha256": __import__("hashlib").sha256(raw_text.encode()).hexdigest()}],
           "node_data": {"disabled": True, "checkMode": True}}],
           "internal_edges": [], "entry_keys": ["source"], "exit_key": "source",
           "project_meta": {"node_checks": {"source": {"target": "source", "enabled": True}},
                            "disabled_nodes": ["source"]}}
    group = groups._group_from_dict(raw, builtin=False)
    assert groups._group_to_dict(group)["nodes"][0]["prompt_texts"]["main"] == raw_text
    monkeypatch.setattr(groups, "get_node_group", lambda name: group)
    monkeypatch.setattr(groups, "sync_run_snapshot_from_canvas_graph", AsyncMock())
    project = SimpleNamespace(id=0, gpt_text_overrides={"kept": "other"}, meta={
        "custom_prompts": {"kept": {"main": "other"}}, "node_checks": {"kept": {"enabled": False}},
        "canvas_graph": {"workflow_id": 1, "nodes": [{"id": "taken", "type": "plan", "position": {"x": 0, "y": 0}, "data": {}}], "edges": []}})
    await groups.insert_node_group(SimpleNamespace(flush=AsyncMock(), commit=AsyncMock()), project, group.group_id)
    actual_id = "taken_2"
    node = next(n for n in project.meta["canvas_graph"]["nodes"] if n["id"] == actual_id)
    assert node["data"]["disabled"] is True and node["data"]["checkMode"] is True
    assert node["data"]["config"]["promptTexts"]["main"] == raw_text
    assert project.meta["node_prompt_assets"][actual_id] == raw["nodes"][0]["prompt_assets"]
    assert project.meta["custom_prompts"][actual_id] == raw["nodes"][0]["prompt_texts"]
    assert project.gpt_text_overrides[actual_id] == raw_text and project.gpt_text_overrides["kept"] == "other"
    assert project.meta["node_checks"][actual_id] == {"target": actual_id, "enabled": True}
    assert project.meta["node_checks"]["kept"] == {"enabled": False}
    assert project.meta["disabled_nodes"] == [actual_id]
