import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import node_groups as groups


def test_actual_group_is_discovered_and_preserves_safe_configuration():
    group = groups.all_groups()["actual_cinema_mode"]
    assert group.title == "актуальный кинорежим"
    assert len(group.nodes) == 27 and len(group.internal_edges) == 26
    raw = json.loads(Path("node_groups/actual_cinema_mode.json").read_text(encoding="utf-8"))
    assert groups._group_to_dict(group)["nodes"] == raw["nodes"]
    assert group.project_meta == {"source_mode": "plan"}
    assert group.pipeline_mode == "v2"
    assert all("result" not in (node.node_config or {}) for node in group.nodes)
    # Привязки промтов — каноном (prompt_variant), а не legacy-контейнером.
    assert "promptSlots" not in json.dumps(raw, ensure_ascii=False)
    assert all(node.prompt_slots is None for node in group.nodes)
    assert sum(1 for node in group.nodes if node.prompt_variant) == 6
    assert any(node.media_options.get("aspectRatio") for node in group.nodes if node.media_options)


@pytest.mark.asyncio
async def test_actual_group_imports_all_nodes_and_only_original_edges(monkeypatch):
    group = groups.all_groups()["actual_cinema_mode"]
    project = SimpleNamespace(
        id=0,
        pipeline_mode="v2",
        meta={"canvas_graph": {"workflow_id": 1, "nodes": [], "edges": [], "saved_at": "2026-12-07T00:00:00Z"}},
    )
    session = SimpleNamespace(flush=AsyncMock(), commit=AsyncMock())
    monkeypatch.setattr(groups, "sync_run_snapshot_from_canvas_graph", AsyncMock())
    await groups.insert_node_group(session, project, group.group_id)
    graph = project.meta["canvas_graph"]
    assert len(graph["nodes"]) == 27 and len(graph["edges"]) == 26
    byid = {n["id"]: n for n in graph["nodes"]}
    for node in group.nodes:
        actual = byid[node.preferred_id]
        assert actual["position"] == {"x": node.dx, "y": node.dy}
        assert actual["data"].get("config") == (node.node_config or None)
        assert actual["data"].get("modelId") == node.model_id
        for key, value in (node.media_options or {}).items():
            assert actual["data"][key] == value
        if node.prompt_variant:
            assert project.meta["prompt_slot_variants"][node.preferred_id] == {
                "main": node.prompt_variant
            }
        assert "promptSlots" not in (actual["data"].get("config") or {})
    assert {(e["source"], e["target"], e["data"]["kind"]) for e in graph["edges"]} == set(group.internal_edges)


@pytest.mark.asyncio
async def test_canvas_export_keeps_canonical_config_and_fractional_positions(monkeypatch):
    captured = {}
    monkeypatch.setattr(groups, "save_custom_group", lambda raw: captured.update(raw))
    monkeypatch.setattr(groups, "unique_group_id", lambda value: value)
    nodes = [
        {"id": "a", "type": "excel_gpt", "position": {"x": 0.123456789, "y": 1.987654321},
         "data": {"config": {"promptSlots": {"main": "chosen"}, "modelId": "canonical"}, "modelId": "legacy", "lastReply": "PRIVATE"}},
        {"id": "b", "type": "locations", "position": {"x": 12.123456789, "y": 3.987654321}, "data": {}},
    ]
    project = SimpleNamespace(meta={"canvas_graph": {"workflow_id": 1, "nodes": nodes, "edges": []}})
    await groups.group_from_canvas(None, project, ["a", "b"], title="sample")
    # config.promptSlots не копируется: main стал prompt_variant, конфиг чист.
    assert captured["nodes"][0]["node_config"] == {"modelId": "canonical"}
    assert captured["nodes"][0]["prompt_variant"] == "chosen"
    assert "prompt_slots" not in captured["nodes"][0]
    assert captured["nodes"][1]["dx"] == 12.123456789 - 0.123456789
    assert captured["nodes"][0]["dy"] == 1.987654321 - ((1.987654321 + 3.987654321) / 2)
    assert "PRIVATE" not in json.dumps(captured)
