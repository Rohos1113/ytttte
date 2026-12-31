"""Explicit own-node rerun must not be mistaken for a leftover worker tick."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import Project, ProjectStatus
from app.services import project_steps
from app.services.excel_gpt_node import excel_gpt_already_completed_no_force

KEY = "n_excel_gpt_pk_backgrounds"
OTHER = "n_excel_gpt_pk_prompts_v2"


@pytest.fixture
def setup(monkeypatch):
    from app.orchestrator.graph import planner
    from app.services import excel_gpt_node, pipeline_worker, project_control, run_sync, sidebar_layout

    project = Project(id=4, slug="isolated-explicit-rerun", topic="test", status=ProjectStatus.enrich_1_ready,
                      meta={"source_mode": "plan", "active_excel_gpt_node_key": KEY,
                            "excel_gpt_completed_keys": [KEY, OTHER], "enrich_completed_slots": [1],
                            "canvas_graph": {"nodes": [{"id": KEY, "type": "excel_gpt", "data": {"slotIndex": 1}}], "edges": []}})
    session = SimpleNamespace(flush=AsyncMock())
    monkeypatch.setattr(planner, "load_graph_for_project", AsyncMock(return_value=SimpleNamespace(_by_id={KEY: {"type": "excel_gpt", "data": {"slotIndex": 1}}})))
    # Tail clearing depends on the graph generation and must not be the only gate.
    monkeypatch.setattr(excel_gpt_node, "clear_excel_gpt_tail_completion", lambda *_: {})
    monkeypatch.setattr(excel_gpt_node, "backfill_overflow_completed_predecessors", lambda *_: [])
    monkeypatch.setattr(excel_gpt_node, "slot_index_from_node", lambda *_: 1)
    monkeypatch.setattr(excel_gpt_node, "running_status_for_slot", lambda *_: ProjectStatus.enriching_1)
    monkeypatch.setattr(project_steps, "clear_step_outputs_for_rerun", AsyncMock(return_value={}))
    monkeypatch.setattr(project_steps, "purge_tmp_gpt_for_step", lambda *_: None)
    prepare = AsyncMock(return_value=True)
    monkeypatch.setattr(run_sync, "prepare_node_for_step_start", prepare)
    for name in ("clear_user_stop_gate", "clear_auto_await_manual_start"):
        monkeypatch.setattr(project_control, name, lambda *_, **__: None)
    monkeypatch.setattr(sidebar_layout, "clear_gen_queue_halted", lambda **_: None)
    monkeypatch.setattr(pipeline_worker, "wake_worker", lambda: None)
    return project, session, prepare


@pytest.mark.parametrize("explicit", [False, True])
async def test_explicit_rerun_removes_only_requested_completion_and_reaches_dispatch(setup, explicit):
    project, session, prepare = setup
    assert excel_gpt_already_completed_no_force(project)
    await project_steps.start_step(session, project, "excel_gpt", node_key=KEY,
                                  skip_queue_guard=True, explicit_ui_start=explicit)
    assert project.status is ProjectStatus.enriching_1
    assert OTHER in project.meta["excel_gpt_completed_keys"]
    assert (KEY in project.meta["excel_gpt_completed_keys"]) is not explicit
    assert excel_gpt_already_completed_no_force(project) is not explicit
    assert not project.meta.get("excel_gpt_ui_force_full")
    assert not project.meta.get("excel_gpt_force_full_rerun")
    prepare.assert_awaited_once()
    handler = AsyncMock()
    if not excel_gpt_already_completed_no_force(project):
        await handler()
    assert handler.await_count == int(explicit)


async def test_failed_prepare_keeps_completion_gate(setup):
    project, session, prepare = setup
    prepare.side_effect = ValueError("node refused")
    with pytest.raises(ValueError, match="node refused"):
        await project_steps.start_step(session, project, "excel_gpt", node_key=KEY,
                                      skip_queue_guard=True, explicit_ui_start=True)
    assert KEY in project.meta["excel_gpt_completed_keys"]
    assert OTHER in project.meta["excel_gpt_completed_keys"]
    assert excel_gpt_already_completed_no_force(project)
