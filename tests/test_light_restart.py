"""The text light node's explicit restart must drop its profile cache."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models import Project, ProjectStatus
from app.services import project_steps
from app.services.plan_cinema import location_lights

KEY = "n_excel_gpt_pk_light"


@pytest.fixture
def setup(monkeypatch):
    from app.orchestrator.graph import planner
    from app.services import excel_gpt_node, pipeline_worker, project_control, run_sync, sidebar_layout

    project = Project(
        id=4,
        slug="isolated-light-restart",
        topic="test",
        status=ProjectStatus.enrich_1_ready,
        meta={
            "source_mode": "plan",
            "active_excel_gpt_node_key": KEY,
            "excel_gpt_completed_keys": [KEY],
            "canvas_graph": {
                "nodes": [{"id": KEY, "type": "excel_gpt", "data": {"slotOverflow": True}}],
                "edges": [],
            },
        },
    )
    session = SimpleNamespace(flush=AsyncMock())
    monkeypatch.setattr(
        planner,
        "load_graph_for_project",
        AsyncMock(return_value=SimpleNamespace(_by_id={KEY: {"type": "excel_gpt", "data": {}}})),
    )
    monkeypatch.setattr(excel_gpt_node, "clear_excel_gpt_tail_completion", lambda *_: {})
    monkeypatch.setattr(excel_gpt_node, "backfill_overflow_completed_predecessors", lambda *_: [])
    monkeypatch.setattr(excel_gpt_node, "slot_index_from_node", lambda *_: 0)
    monkeypatch.setattr(excel_gpt_node, "running_status_for_slot", lambda *_: ProjectStatus.enriching_1)
    monkeypatch.setattr(project_steps, "clear_step_outputs_for_rerun", AsyncMock(return_value={}))
    monkeypatch.setattr(project_steps, "purge_tmp_gpt_for_step", lambda *_: None)
    monkeypatch.setattr(run_sync, "prepare_node_for_step_start", AsyncMock(return_value=True))
    for name in ("clear_user_stop_gate", "clear_auto_await_manual_start"):
        monkeypatch.setattr(project_control, name, lambda *_, **__: None)
    monkeypatch.setattr(sidebar_layout, "clear_gen_queue_halted", lambda **_: None)
    monkeypatch.setattr(pipeline_worker, "wake_worker", lambda: None)

    invalidate = MagicMock(return_value=15)
    monkeypatch.setattr(location_lights, "invalidate_source_keys", invalidate)
    return project, session, invalidate


@pytest.mark.parametrize(("force_wipe", "calls"), [(True, 1), (False, 0), (None, 0)])
async def test_only_force_restart_invalidates_profiles(setup, force_wipe, calls):
    project, session, invalidate = setup
    await project_steps.start_step(
        session,
        project,
        "excel_gpt",
        node_key=KEY,
        skip_queue_guard=True,
        explicit_ui_start=True if force_wipe is not None else False,
        force_wipe=force_wipe,
    )
    assert invalidate.call_count == calls
    if calls:
        invalidate.assert_called_once_with(project)
