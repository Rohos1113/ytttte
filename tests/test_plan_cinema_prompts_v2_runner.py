from __future__ import annotations

import copy
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import image_prompts_v2_runner as runner
from app.services.plan_cinema import nodes

_installer = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts" / "add_camera_prompt_node.py")
)
NODE_ID = _installer["NODE_ID"]
proposed_graph = _installer["proposed_graph"]


@pytest.mark.asyncio
async def test_runner_publishes_once_without_style_or_provider(monkeypatch, tmp_path):
    scene = SimpleNamespace(uuid="scene", number=1, image_prompt="old", attrs={"кадры": [{"id": "S1-K1"}]})
    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock())
    output = {"id": "S1-K1", "промт_картинки": "c12 start", "image_prompt_v2": {"status": "ready"}}
    result = {
        "entries": [{"scene_uuid": "scene", "scene_number": 1, "cards": [output]}],
        "counts": {"ready": 1, "blocked": 0, "skipped": 0},
        "source_fingerprint": "key",
    }
    monkeypatch.setattr(runner.apply, "load_scenes", AsyncMock(return_value=[scene]))
    monkeypatch.setattr(runner.apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(runner.apply, "load_backgrounds", AsyncMock(return_value={}))
    write = AsyncMock()
    monkeypatch.setattr(runner.apply, "write_scene_attrs", write)
    monkeypatch.setattr(runner.image_prompts_v2, "build_project", lambda *args: copy.deepcopy(result))
    monkeypatch.setattr(runner.image_prompts_v2, "fingerprint_sources", lambda *args: "key")
    monkeypatch.setattr(nodes, "_read_master", lambda *args: "template")
    monkeypatch.setattr(nodes, "_resolve_style", lambda *args: pytest.fail("style was read"))
    monkeypatch.setattr(nodes, "_ask_json", lambda *args: pytest.fail("provider was called"))
    response = await runner.run_prompts_v2(session, project, node_key=NODE_ID)
    session.commit.assert_awaited_once()
    session.rollback.assert_not_awaited()
    write.assert_awaited_once_with(session, project, "scene", {"кадры": [output]})
    assert scene.image_prompt == "c12 start"
    assert response.gate_status == "pass"
    assert response.output_paths[0].is_file()


@pytest.mark.asyncio
async def test_runner_rejects_changed_source_before_any_publication(monkeypatch, tmp_path):
    scene = SimpleNamespace(uuid="scene", number=1, image_prompt="old", attrs={"кадры": [{"id": "S1-K1"}]})
    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock())
    result = {
        "entries": [{"scene_uuid": "scene", "scene_number": 1, "cards": []}],
        "counts": {"ready": 1, "blocked": 0, "skipped": 0},
        "source_fingerprint": "old",
    }
    for name, value in (("load_scenes", [scene]), ("load_characters", {}), ("load_backgrounds", {})):
        monkeypatch.setattr(runner.apply, name, AsyncMock(return_value=value))
    write = AsyncMock()
    monkeypatch.setattr(runner.apply, "write_scene_attrs", write)
    monkeypatch.setattr(runner.image_prompts_v2, "build_project", lambda *args: result)
    monkeypatch.setattr(runner.image_prompts_v2, "fingerprint_sources", lambda *args: "changed")
    monkeypatch.setattr(nodes, "_read_master", lambda *args: "template")
    with pytest.raises(RuntimeError, match="изменились"):
        await runner.run_prompts_v2(session, project, node_key=NODE_ID)
    write.assert_not_awaited()
    session.commit.assert_not_awaited()
    session.rollback.assert_awaited_once()
    assert scene.image_prompt == "old"


def test_opt_in_registry_and_graph_are_separate_and_idempotent():
    spec = nodes.plan_cinema_node_spec(NODE_ID)
    assert spec.kind == "prompts_v2" and spec.uses_model is False
    assert nodes.plan_cinema_node_spec("n_excel_gpt_pk_prompts").uses_model is True
    graph = {
        "nodes": [
            {"id": "bg", "type": "backgrounds", "position": {"x": 0, "y": 0}, "data": {}},
            {"id": "img", "type": "images", "position": {"x": 390, "y": 0}, "data": {}},
        ],
        "edges": [{"id": "bg_img", "source": "bg", "target": "img", "data": {"kind": "after"}}],
    }
    old = copy.deepcopy(graph)
    changed = proposed_graph(graph)
    assert graph == old
    assert proposed_graph(changed) == changed
    assert changed["edges"][0]["target"] == NODE_ID
    assert changed["edges"][-1]["source"] == NODE_ID
    assert len(changed["nodes"]) == 3
