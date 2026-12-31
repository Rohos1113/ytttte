"""A queued UI request must not replace the live node's execution context."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.models import Project, ProjectStatus
from app.services import excel_gpt_node, project_steps
from app.web.routers import projects


@pytest.mark.parametrize("running_status", [ProjectStatus.generating_hero, ProjectStatus.enriching_1])
async def test_queued_request_defers_context_and_wipe(monkeypatch, running_status):
    active = "n_excel_gpt_pk_backgrounds"
    target = "n_excel_gpt_pk_logic"
    project = Project(id=4, slug="queue-isolation", topic="test", status=running_status,
                      meta={"active_excel_gpt_node_key": active,
                            "excel_gpt_stop_after_key": active, "live_option": True})
    original = dict(project.meta)
    session = SimpleNamespace(get=AsyncMock(return_value=project), refresh=AsyncMock())
    monkeypatch.setattr(projects, "commit_with_retry", AsyncMock())
    monkeypatch.setattr(projects, "publish_project_event", AsyncMock())
    monkeypatch.setattr(projects, "_from_action_layer", AsyncMock(return_value=False))
    start = AsyncMock(return_value=ProjectStatus.enriching_1)
    monkeypatch.setattr(projects, "start_step", start)
    wipe = Mock()
    monkeypatch.setattr(excel_gpt_node, "wipe_node_result_outputs", wipe)
    try:
        await projects.run_project_step(
            4, "excel_gpt", node_key=target, mode="full", force_wipe=True,
            only_node=True, scene_numbers=None, run_cap_credits=None, run_tag=None,
            action_operator=None, action_plan=None, session=session,
        )
        queued = project.meta[project_steps.MANUAL_QUEUE_KEY]
        assert queued["mode"] == "full"
        assert queued["only_node"] is True
        assert {k: v for k, v in project.meta.items() if k != project_steps.MANUAL_QUEUE_KEY} == original
        assert project.status is running_status
        wipe.assert_not_called()
        start.assert_not_awaited()

        monkeypatch.setattr(project_steps, "start_step", start)
        assert await project_steps.start_queued_manual_start(session, project) is None
        wipe.assert_not_called()
        project.status = ProjectStatus.hero_ready

        async def actual_start(*args, **kwargs):
            assert project.meta["active_excel_gpt_node_key"] == target
            assert project.meta["excel_gpt_stop_after_key"] == target
            wipe.assert_called_once_with(project, target)
            return ProjectStatus.enriching_1

        start.side_effect = actual_start
        assert await project_steps.start_queued_manual_start(session, project) == "enriching_1"
        assert project_steps.MANUAL_QUEUE_KEY not in project.meta
        start.assert_awaited_once()
    finally:
        project_steps.QUEUED_START_IDS.discard(4)


async def test_resume_queue_preserves_outputs(monkeypatch):
    project = Project(id=4, slug="queue-resume", topic="test", status=ProjectStatus.hero_ready, meta={})
    wipe = Mock()
    monkeypatch.setattr(excel_gpt_node, "wipe_node_result_outputs", wipe)
    monkeypatch.setattr(project_steps, "start_step", AsyncMock(return_value=ProjectStatus.enriching_1))
    project_steps.queue_manual_start(project, "excel_gpt", node_key="target", force_wipe=False)
    assert await project_steps.start_queued_manual_start(SimpleNamespace(), project) == "enriching_1"
    wipe.assert_not_called()
