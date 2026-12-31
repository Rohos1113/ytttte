"""Canvas-only light nodes use NodeRun without touching Project.status."""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, NodeRun, NodeRunStatus, Project, Workflow, WorkflowRun
from app.services.node_status_machine import fail_node
from app.services.plan_cinema import light_jobs


@pytest.fixture
async def mem_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    monkeypatch.setattr("app.db.session_scope", scope)
    monkeypatch.setattr("app.services.run_sync.session_scope", scope)
    yield scope
    await engine.dispose()


async def _seed_light_project(scope, monkeypatch, project_slug: str = "light-run"):
    node = {
        "id": "n_locations_light",
        "type": "locations_light",
        "position": {"x": 1, "y": 1},
        "data": {},
    }
    async with scope() as session:
        workflow = Workflow(name="wf", is_default=False, nodes=[], edges=[])
        session.add(workflow)
        await session.flush()
        project = Project(
            slug=project_slug,
            topic="t",
            meta={"canvas_graph": {"workflow_id": workflow.id, "nodes": [node], "edges": []}},
        )
        session.add(project)
        await session.flush()
        project_id, workflow_id = project.id, workflow.id
        await session.commit()

    async def default_workflow(_session=None):
        return workflow_id

    monkeypatch.setattr("app.services.run_sync._get_default_workflow_id", default_workflow)
    return project_id


@pytest.mark.asyncio
async def test_custom_light_node_marks_noderun_running_then_done(mem_db, monkeypatch):
    node = {
        "id": "n_locations_light",
        "type": "locations_light",
        "position": {"x": 1, "y": 1},
        "data": {},
    }
    async with mem_db() as session:
        workflow = Workflow(name="wf", is_default=False, nodes=[], edges=[])
        session.add(workflow)
        await session.flush()
        project = Project(
            slug="light-run-1",
            topic="t",
            meta={"canvas_graph": {"workflow_id": workflow.id, "nodes": [node], "edges": []}},
        )
        session.add(project)
        await session.flush()
        project_id, workflow_id = project.id, workflow.id
        await session.commit()

    async def default_workflow(_session=None):
        return workflow_id

    monkeypatch.setattr("app.services.run_sync._get_default_workflow_id", default_workflow)

    async with mem_db() as session:
        project = await session.get(Project, project_id)
        await light_jobs.prepare_node_run(session, project, "n_locations_light")
    async with mem_db() as session:
        nr = (
            await session.execute(select(NodeRun).where(NodeRun.node_key == "n_locations_light"))
        ).scalar_one()
        assert nr.status == NodeRunStatus.running
        assert nr.node_type == "locations_light"

    async with mem_db() as session:
        project = await session.get(Project, project_id)
        await light_jobs.finish_node_run(session, project, "n_locations_light")
    async with mem_db() as session:
        nr = (
            await session.execute(select(NodeRun).where(NodeRun.node_key == "n_locations_light"))
        ).scalar_one()
        assert nr.status == NodeRunStatus.done
        assert nr.progress == 100
        # Project.status is the old linear marker and must not be moved by this node.
        project = await session.get(Project, project_id)
        assert project.status.value == "new"
        run = (
            await session.execute(
                select(WorkflowRun).where(WorkflowRun.project_id == project_id)
            )
        ).scalar_one()
        assert run.project_id == project_id


@pytest.mark.asyncio
async def test_job_holds_heartbeat_while_light_images_are_generated(mem_db, monkeypatch):
    project_id = await _seed_light_project(mem_db, monkeypatch, "light-heartbeat")

    entered: list[tuple[int, str]] = []
    rendered_at: list[tuple[int, str]] = []
    progress_seen: list[tuple[int, int]] = []

    @asynccontextmanager
    async def fake_heartbeat(pid, key):
        entered.append((pid, key))
        yield

    async def fake_set_progress(pid, key, done, total):
        progress_seen.append((done, total))

    async def fake_render(_session, _project, *, node_key, force, on_progress=None):
        assert entered == [(project_id, "n_locations_light")]
        rendered_at.append((project_id, node_key))
        if on_progress is not None:
            await on_progress(1, 2)
        return {"made": 0, "reused": 15}

    from app.services.plan_cinema import light_images

    monkeypatch.setattr("app.services.node_run_heartbeat.node_run_heartbeat", fake_heartbeat)
    monkeypatch.setattr(light_jobs, "set_node_progress", fake_set_progress)
    monkeypatch.setattr(light_images, "render_locations_light", fake_render)

    await light_jobs._run_job(project_id, "n_locations_light", False)

    assert rendered_at == [(project_id, "n_locations_light")]
    assert progress_seen == [(1, 2)]
    async with mem_db() as session:
        nr = (
            await session.execute(select(NodeRun).where(NodeRun.node_key == "n_locations_light"))
        ).scalar_one()
        assert nr.status == NodeRunStatus.done


@pytest.mark.asyncio
async def test_node_progress_writes_percent_and_text(mem_db, monkeypatch):
    project_id = await _seed_light_project(mem_db, monkeypatch, "light-progress")

    async with mem_db() as session:
        project = await session.get(Project, project_id)
        await light_jobs.prepare_node_run(session, project, "n_locations_light")

    await light_jobs.set_node_progress(project_id, "n_locations_light", 1, 2)

    async with mem_db() as session:
        nr = (
            await session.execute(select(NodeRun).where(NodeRun.node_key == "n_locations_light"))
        ).scalar_one()
        assert nr.progress == 50
        assert nr.progress_text == "Обработано: 1 из 2 (50%)"
        unit = nr.meta["unit_progress"]
        assert unit["done"] == 1
        assert unit["total"] == 2
        assert unit["progress"] == 50
        assert unit["complete"] is False


@pytest.mark.asyncio
async def test_successful_light_job_heals_a_false_failed_noderun(mem_db, monkeypatch):
    project_id = await _seed_light_project(mem_db, monkeypatch, "light-heal")

    async with mem_db() as session:
        project = await session.get(Project, project_id)
        await light_jobs.prepare_node_run(session, project, "n_locations_light")
    async with mem_db() as session:
        nr = (
            await session.execute(select(NodeRun).where(NodeRun.node_key == "n_locations_light"))
        ).scalar_one()
        fail_node(
            nr,
            "прервано: рабочий процесс не активен",
            project_id=project_id,
            initiator="background_reconcile",
        )
        await session.commit()

    async with mem_db() as session:
        project = await session.get(Project, project_id)
        await light_jobs.finish_node_run(session, project, "n_locations_light")

    async with mem_db() as session:
        nr = (
            await session.execute(select(NodeRun).where(NodeRun.node_key == "n_locations_light"))
        ).scalar_one()
        assert nr.status == NodeRunStatus.done
        assert nr.error is None
        assert nr.progress == 100
