import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import node_groups, prompt_library, prompt_store


def asset(step, name, text):
    return {"step": step, "name": name, "text": text,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


@pytest.mark.asyncio
@pytest.mark.parametrize("collide", [False, True])
async def test_actual_group_uses_exact_assets_without_local_library(monkeypatch, collide):
    group = node_groups.all_groups()["actual_cinema_mode"]
    assert sum(len(n.prompt_assets or []) for n in group.nodes) >= 10
    taken = [{"id": n.preferred_id, "type": "plan", "position": {"x": 0, "y": 0}, "data": {}}
             for n in group.nodes] if collide else []
    project = SimpleNamespace(id=0, tenant_id=None, topic="", prompt_overrides={},
                              gpt_text_overrides={}, meta={"canvas_graph": {
                                  "workflow_id": 1, "nodes": taken, "edges": [],
                                  "saved_at": "2026-12-09T00:00:00Z"}})
    monkeypatch.setattr(node_groups, "sync_run_snapshot_from_canvas_graph", AsyncMock())
    await node_groups.insert_node_group(SimpleNamespace(flush=AsyncMock(), commit=AsyncMock()),
                                        project, group.group_id)
    monkeypatch.setattr(prompt_store, "resolve", lambda *args, **kwargs: "OTHER PC LIBRARY")
    monkeypatch.setattr(prompt_library, "prompt_exists", lambda *args, **kwargs: False)
    for spec in group.nodes:
        nid = spec.preferred_id + ("_2" if collide else "")
        for a in spec.prompt_assets or []:
            assert prompt_library.read_prompt(a["step"], a["name"], project=project, node_key=nid) == a["text"]
        for slot, name in (spec.node_config or {}).get("promptSlots", {}).items():
            a = next((a for a in spec.prompt_assets or [] if a["name"] == name), None)
            if a:
                chosen, source = prompt_library.resolve_project_prompt_with_source(
                    {}, a["step"], meta=project.meta, node_key=nid, slot_id=slot)
                assert (chosen, source) == (name, "slot")
    assert project.meta["node_checks"] == group.project_meta["node_checks"]


def test_unique_legacy_step_resolves_imported_node_without_global_library(monkeypatch):
    text = "Raw {{ТЕМА}}\n  trailing  \n"
    p = SimpleNamespace(meta={"node_prompt_assets": {"music_2": [asset("music", "calibrated", text)]},
                              "canvas_graph": {"nodes": [{"id": "music_2", "data": {
                                  "config": {"promptSlots": {"main": "calibrated"}}}}]}},
                        prompt_overrides={})
    monkeypatch.setattr(prompt_library, "prompt_exists", lambda *a, **k: False)
    assert prompt_library.resolve_project_prompt_with_source({}, "music", meta=p.meta) == ("calibrated", "slot")
    assert prompt_library.read_prompt("music", "calibrated", project=p) == text
    p.meta["node_prompt_assets"]["music_2"][0]["text"] += "broken"
    with pytest.raises(ValueError, match="Изменён"):
        prompt_library.read_prompt("music", "calibrated", project=p)
