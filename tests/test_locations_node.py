"""Registration and real start/dispatch contract for the Locations node (no network)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import ProjectStatus
from app.orchestrator.node_registry import (
    NODE_TYPE_TO_READY,
    NODE_TYPE_TO_RUNNING,
    NODE_TYPE_TO_STEP_CODE,
    WORKER_ACTIVE_STATUSES,
)
from app.orchestrator.pipeline_steps import step_by_code, step_by_running_status
from app.orchestrator.steps import generate_locations
from app.services import project_steps
from app.services.project_state import is_running_status


def test_locations_are_a_distinct_image_work_node():
    from app.services.project_graph import normalize_graph
    from app.services.vibecode_catalog import IMAGE_NODE_TYPES
    from app.web.routers.workflows import NODE_LABELS

    assert NODE_TYPE_TO_STEP_CODE["locations"] == "loc"
    assert NODE_TYPE_TO_RUNNING["locations"] == ProjectStatus.generating_locations
    assert NODE_TYPE_TO_READY["locations"] == ProjectStatus.locations_ready
    assert ProjectStatus.generating_locations in WORKER_ACTIVE_STATUSES
    assert is_running_status(ProjectStatus.generating_locations)
    assert step_by_code("loc").title == "Локации"
    assert step_by_running_status(ProjectStatus.generating_locations).code == "loc"
    assert "locations" in IMAGE_NODE_TYPES
    assert NODE_LABELS["locations"] == "Локации"
    nodes, _, check = normalize_graph([{
        "id": "n_locations", "type": "locations", "data": {"label": "Локации"},
        "position": {"x": 100, "y": 100},
    }], [])
    assert check["valid"] and nodes[0]["type"] == "locations"


@pytest.mark.asyncio
async def test_locations_step_consumes_manual_authorization_and_persists_images(monkeypatch):
    from app.services.plan_cinema import locations_render

    project = SimpleNamespace(meta={"locations_retry_run": "a" * 32}, status=ProjectStatus.generating_locations)
    session = SimpleNamespace(commit=AsyncMock())
    worker = AsyncMock(return_value=(12, 0))
    monkeypatch.setattr(locations_render, "render_missing", worker)
    await generate_locations.run(session, project)
    worker.assert_awaited_once_with(session, project, retry_run="a" * 32)
    assert "locations_retry_run" not in project.meta
    assert project.status == ProjectStatus.locations_ready


@pytest.mark.asyncio
async def test_partial_locations_failure_still_completes_step(monkeypatch):
    from app.services.plan_cinema import locations_render

    project = SimpleNamespace(meta={"locations_retry_run": "b" * 32}, status=ProjectStatus.generating_locations)
    session = SimpleNamespace(commit=AsyncMock())

    async def reject(*args, **kwargs):
        project.meta = {**project.meta, "location_render_failures": {"codes": ["f18"], "errors": {"f18": "rejected"}}}
        return 11, 0

    monkeypatch.setattr(locations_render, "render_missing", reject)
    await generate_locations.run(session, project)
    assert project.status == ProjectStatus.locations_ready
    assert "locations_retry_run" not in project.meta
    assert session.commit.await_count >= 1


@pytest.mark.asyncio
async def test_manual_start_arms_locations_without_provider_requests(monkeypatch):
    from app.services import (
        mass_factory,
        pipeline_worker,
        project_control,
        run_sync,
        sidebar_layout,
        step_cancel,
        xlsx_flow_locks,
    )

    project = SimpleNamespace(id=9999, status=ProjectStatus.enrich_1_ready, meta={}, updated_at=None,
        auto_mode=False)
    session = SimpleNamespace(flush=AsyncMock())
    monkeypatch.setattr(mass_factory, "assert_not_factory_template_for_generation", lambda *a: None)
    monkeypatch.setattr(mass_factory, "mass_parent_id", lambda *a: None)
    monkeypatch.setattr(project_control, "clear_user_stop_gate", lambda *a, **k: None)
    monkeypatch.setattr(project_control, "clear_auto_await_manual_start", lambda *a: None)
    monkeypatch.setattr(sidebar_layout, "clear_gen_queue_halted", lambda **k: None)
    monkeypatch.setattr(step_cancel, "kill_active_generation", lambda *a, **k: None)
    monkeypatch.setattr(xlsx_flow_locks, "clear_xlsx_flow_locks", lambda *a: None)
    monkeypatch.setattr(project_steps, "purge_tmp_gpt_for_step", lambda *a: 0)
    monkeypatch.setattr(project_steps, "clear_stop", lambda *a: None)
    monkeypatch.setattr(project_steps, "clear_step_outputs_for_rerun", AsyncMock(return_value={}))
    monkeypatch.setattr(run_sync, "prepare_node_for_step_start", AsyncMock())
    wake = []
    monkeypatch.setattr(pipeline_worker, "wake_worker", lambda: wake.append(True))
    result = await project_steps.start_step(session, project, "loc", node_key="n_locations", explicit_ui_start=True)
    assert result == ProjectStatus.generating_locations and len(project.meta["locations_retry_run"]) == 32
    assert wake == [True]
