"""Partial image runs finish images, even when restoring a prompt-ready project."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import NodeRun, NodeRunStatus, ProjectStatus
from app.services import run_sync


@pytest.mark.asyncio
async def test_scoped_images_complete_images_instead_of_restored_ready_node(monkeypatch):
    images = NodeRun(node_key="n_images", node_type="images", status=NodeRunStatus.running)
    prompts = NodeRun(node_key="n_image_prompts", node_type="img_pr", status=NodeRunStatus.done)
    run = SimpleNamespace(id=1, node_runs=[prompts, images], nodes_snapshot=[])
    project = SimpleNamespace(id=1, status=ProjectStatus.image_prompts_ready,
                              meta={"plan_cinema_scene_scope": {
                                  "node_key": "n_images", "scene_numbers": [1],
                                  "previous_status": "image_prompts_ready"}})
    monkeypatch.setattr("app.services.canvas_graph.sync_run_snapshot_from_canvas_graph", AsyncMock())
    monkeypatch.setattr(run_sync, "_workflow_run_with_nodes", AsyncMock(return_value=run))
    monkeypatch.setattr(run_sync, "publish_node_event", AsyncMock())
    await run_sync.complete_active_node_for_step(
        SimpleNamespace(flush=AsyncMock()), project,
        prev_status=ProjectStatus.generating_images,
        new_status=ProjectStatus.image_prompts_ready,
    )
    assert images.status == NodeRunStatus.done
    assert prompts.status == NodeRunStatus.done
    assert project.status == ProjectStatus.image_prompts_ready
