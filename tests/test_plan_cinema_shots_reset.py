"""Full Shots starts regenerate; resume retains DB and received-reply progress."""
from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import ProjectStatus
from app.services import excel_gpt_node, node_jobs, project_steps
from app.services.plan_cinema import apply, nodes
from app.services.reset_step import clear_step_outputs_for_rerun
from app.web.routers import projects

pytest_plugins = ("tests.test_run_sparse_shots_wiring",)


@pytest.mark.parametrize("force_wipe", [True, False], ids=["full", "resume"])
@pytest.mark.parametrize("saved_in_db", [True, False], ids=["completed-scene", "received-reply"])
async def test_run_route_shots_full_regenerates_while_resume_reuses_progress(
    wiring, monkeypatch, force_wipe, saved_in_db,
):
    from sqlalchemy.orm import attributes

    from app.orchestrator.graph import planner

    w = wiring
    node_key = "n_excel_gpt_pk_shots"
    # Produce a real, valid received-reply checkpoint with the actual runner.
    await nodes._run_shots(w.session, w.project, node_key=node_key)
    old_fields = copy.deepcopy(w.apply.write_scene_attrs.await_args.args[3])
    if saved_in_db:
        w.frame.attrs.update(old_fields)
    w.frame.attrs.update({"сцена": "Keep scene", "персонажи": ["c01"],
                          "промт_картинки": "Keep neighbor prompt"})
    before_attrs = copy.deepcopy(w.frame.attrs)
    untouched = copy.deepcopy(w.untouched.attrs)
    spatial_path = w.tmp / "spatial-layout-v1.json"
    spatial_before = spatial_path.read_bytes()
    adaptive = w.tmp / "shots-adaptive" / "old-run" / "accepted.json"
    adaptive.parent.mkdir(parents=True)
    adaptive.write_text("{}", encoding="utf-8")
    neighbor = w.tmp / "excel_gpt_uploads" / "neighbor" / "gpt_reply.txt"
    neighbor.parent.mkdir(parents=True)
    neighbor.write_text("keep", encoding="utf-8")

    p = w.project
    p.status = ProjectStatus.paused
    p.auto_mode = False
    p.prompt_overrides = {}
    p.meta = {"active_excel_gpt_node_key": node_key, "excel_gpt_completed_keys": [node_key]}
    w.session.get = AsyncMock(return_value=p)
    w.session.refresh = AsyncMock()
    w.session.flush = AsyncMock()
    graph = SimpleNamespace(_by_id={node_key: {"type": "excel_gpt", "data": {"slotIndex": 0}}})
    monkeypatch.setattr(planner, "load_graph_for_project", AsyncMock(return_value=graph))
    monkeypatch.setattr(apply, "load_scenes", w.apply.load_scenes)
    monkeypatch.setattr(node_jobs, "supports_parallel_step", lambda _: False)
    monkeypatch.setattr(node_jobs, "is_node_job_live", lambda *_: False)
    monkeypatch.setattr(node_jobs, "project_has_live_jobs", lambda *_: False)
    monkeypatch.setattr(project_steps, "manual_start_is_busy", lambda *_: False)
    monkeypatch.setattr(attributes, "flag_modified", lambda *_: None)
    monkeypatch.setattr(projects, "commit_with_retry", AsyncMock())
    monkeypatch.setattr(projects, "publish_project_event", AsyncMock())
    monkeypatch.setattr(projects, "sync_run_for_project", AsyncMock())
    monkeypatch.setattr(projects, "_from_action_layer", AsyncMock(return_value=False))
    monkeypatch.setattr(excel_gpt_node, "node_config", lambda *_: {})

    async def start(session, project, step_code, **kwargs):
        summary = await clear_step_outputs_for_rerun(
            session, project, step_code, force_wipe=kwargs["force_wipe"],
        )
        assert "error" not in summary.get("excel_gpt", {})
        expected_attrs = {k: v for k, v in before_attrs.items() if k != "кадры"} if force_wipe else before_attrs
        assert w.frame.attrs == expected_attrs
        assert adaptive.exists() is (not force_wipe)
        assert bool(list((w.tmp / "shots-received").glob("*.json"))) is (not force_wipe)
        await nodes._run_shots(session, project, node_key=kwargs["node_key"])

    monkeypatch.setattr(projects, "start_step", start)
    await projects.run_project_step(
        p.id, "excel_gpt", node_key=node_key, mode="full" if force_wipe else "resume",
        force_wipe=force_wipe, only_node=True, scene_numbers=None,
        run_cap_credits=None, run_tag=None, action_operator=None, action_plan=None,
        session=w.session,
    )
    assert w.planner.await_count == (2 if force_wipe else 1)
    assert w.untouched.attrs == untouched
    assert spatial_path.read_bytes() == spatial_before
    assert neighbor.read_text(encoding="utf-8") == "keep"
