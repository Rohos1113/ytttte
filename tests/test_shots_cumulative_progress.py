from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.node_progress import project_run_progress


@pytest.mark.asyncio
@pytest.mark.parametrize("status,expected", [("running", 94), ("pending", 94), ("failed", 94), ("done", 94)])
async def test_shots_counts_saved_scenes_not_retry_pending_jobs(monkeypatch, tmp_path, status, expected):
    from app.services.plan_cinema import apply

    scenes = [SimpleNamespace(attrs={"кадры": [{"id": f"shot-{i}"}]}) for i in range(33)]
    scenes += [SimpleNamespace(attrs={}), SimpleNamespace(attrs={"кадры": []})]
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=scenes))
    now = datetime.utcnow()
    node = SimpleNamespace(id=1, workflow_run_id=1, node_key="n_excel_gpt_pk_shots", node_type="excel_gpt",
                           status=status, progress=0, progress_text=None, error=None,
                           hitl_request_id=None, attempts=1, started_at=None, finished_at=None,
                           updated_at=now, meta={})
    run = SimpleNamespace(id=1, workflow_id=1, project_id=1, status="running",
                          started_at=None, finished_at=None, created_at=now, updated_at=now,
                          nodes_snapshot=[], edges_snapshot=[], node_runs=[node])
    project = SimpleNamespace(id=1, data_dir=tmp_path)
    result = await project_run_progress(None, project, run)
    projected = result.node_runs[0]
    assert projected.progress == expected
    assert projected.meta["unit_progress"]["done"] == 33
    assert projected.meta["unit_progress"]["total"] == 35
    assert projected.progress_text == "Принято сцен: 33/35"
    assert node.progress == 0


@pytest.mark.asyncio
async def test_shots_all_saved_is_not_complete_while_worker_runs(monkeypatch, tmp_path):
    from app.services.plan_cinema import apply

    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[SimpleNamespace(attrs={"кадры": [{}]})]))
    now = datetime.utcnow()
    node = SimpleNamespace(id=1, workflow_run_id=1, node_key="n_excel_gpt_pk_shots", node_type="excel_gpt",
                           status="running", progress=0, progress_text=None, error=None,
                           hitl_request_id=None, attempts=1, started_at=None, finished_at=None,
                           updated_at=now, meta={})
    run = SimpleNamespace(id=1, workflow_id=1, project_id=1, status="running",
                          started_at=None, finished_at=None, created_at=now, updated_at=now,
                          nodes_snapshot=[], edges_snapshot=[], node_runs=[node])
    result = await project_run_progress(None, SimpleNamespace(id=1, data_dir=tmp_path), run)
    assert result.node_runs[0].progress == 99
