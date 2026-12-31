"""Scene-scoped owners must not leak their selection to explicit full starts."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.models import ProjectStatus
from app.services import node_jobs, project_steps
from app.services.plan_cinema.scene_scope import SCOPE_KEY
from app.web.routers import projects


@pytest.mark.asyncio
async def test_full_start_queues_behind_scoped_owner(monkeypatch):
    scope = {"node_key": "images", "scene_numbers": [2], "previous_status": "paused"}
    project = SimpleNamespace(
        id=991, status=ProjectStatus.generating_backgrounds, auto_mode=False,
        meta={SCOPE_KEY: scope},
    )
    session = SimpleNamespace(get=AsyncMock(return_value=project), refresh=AsyncMock())
    spawn = Mock()
    monkeypatch.setattr(node_jobs, "supports_parallel_step", lambda _: True)
    monkeypatch.setattr(node_jobs, "is_node_job_live", lambda *_: False)
    monkeypatch.setattr(node_jobs, "node_slots_free", lambda: 1)
    monkeypatch.setattr(node_jobs, "spawn_step_node_job", spawn)
    monkeypatch.setattr(project_steps, "manual_start_is_busy", lambda *_: True)
    monkeypatch.setattr(projects, "commit_with_retry", AsyncMock())
    monkeypatch.setattr(projects, "publish_project_event", AsyncMock())
    monkeypatch.setattr(projects, "_from_action_layer", AsyncMock(return_value=False))

    await projects.run_project_step(
        project_id=project.id, step_code="img", node_key="images", only_node=False,
        scene_numbers=None, force_wipe=False, run_cap_credits=None, run_tag=None,
        action_operator=None, action_plan=None, session=session,
    )

    spawn.assert_not_called()
    assert project.meta[SCOPE_KEY] == scope  # Owner retains its legitimate selection.
    queued = project.meta[project_steps.MANUAL_QUEUE_KEY]
    assert queued["meta_patch"][SCOPE_KEY] is None
    project_steps.QUEUED_START_IDS.discard(project.id)


@pytest.mark.asyncio
async def test_direct_full_start_clears_stale_scope_before_start(monkeypatch):
    from sqlalchemy.orm import attributes

    project = SimpleNamespace(
        id=993, status=ProjectStatus.paused, auto_mode=False,
        meta={SCOPE_KEY: {"node_key": "images", "scene_numbers": [2]}, "keep": True},
    )
    session = SimpleNamespace(get=AsyncMock(return_value=project), refresh=AsyncMock())
    monkeypatch.setattr(node_jobs, "supports_parallel_step", lambda _: False)
    monkeypatch.setattr(project_steps, "manual_start_is_busy", lambda *_: False)
    monkeypatch.setattr(attributes, "flag_modified", lambda *_: None)
    monkeypatch.setattr(projects, "commit_with_retry", AsyncMock())
    monkeypatch.setattr(projects, "publish_project_event", AsyncMock())
    monkeypatch.setattr(projects, "sync_run_for_project", AsyncMock())
    monkeypatch.setattr(projects, "_from_action_layer", AsyncMock(return_value=False))

    async def start(_session, current, *_args, **_kwargs):
        assert SCOPE_KEY not in current.meta
        assert current.meta["keep"] is True

    monkeypatch.setattr(projects, "start_step", start)
    await projects.run_project_step(
        project_id=project.id, step_code="img", node_key="images", only_node=False,
        scene_numbers=None, force_wipe=False, run_cap_credits=None, run_tag=None,
        action_operator=None, action_plan=None, session=session,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("requested_scope", [None, {"node_key": "images", "scene_numbers": [3]}])
async def test_queued_scope_patch_applied_before_start(monkeypatch, requested_scope):
    project = SimpleNamespace(
        id=992, status=ProjectStatus.paused,
        meta={SCOPE_KEY: {"node_key": "images", "scene_numbers": [2]}, "keep": True},
    )
    project_steps.queue_manual_start(
        project, "img", node_key="images", meta_patch={SCOPE_KEY: requested_scope},
    )

    async def start(_session, current, *_args, **_kwargs):
        assert current.meta.get(SCOPE_KEY) == requested_scope
        assert current.meta["keep"] is True
        return ProjectStatus.generating_images

    monkeypatch.setattr(project_steps, "start_step", start)
    assert await project_steps.start_queued_manual_start(None, project) == "generating_images"
    assert project_steps.MANUAL_QUEUE_KEY not in project.meta
