"""Accepted units survive reentry in one execution, never a new explicit run."""
import json
from types import SimpleNamespace

import pytest

from app.services.node_progress import (
    accept_root,
    accepted_fraction,
    begin_roots,
    finish_progress,
    progress_path,
    progress_root,
    saved_progress,
    track_node_progress,
)


def snapshot(project):
    return json.loads(progress_path(project, "node").read_text(encoding="utf-8"))


def test_same_run_reentry_restores_before_first_write_and_begin_is_idempotent(tmp_path):
    project = SimpleNamespace(data_dir=tmp_path)
    scope = (17, "2026-12-11T10:00:00")
    with track_node_progress(project, "node", scope=scope):
        begin_roots(4)
        accept_root("a")
        accept_root("b")
        begin_roots(4)
        assert snapshot(project)["progress"] == 50
    with track_node_progress(project, "node", scope=scope) as tracker:
        assert snapshot(project)["progress"] == 50
        begin_roots(4)
        accept_root("a")
        assert snapshot(project)["progress"] == 50
        accept_root("c")
        assert snapshot(project)["progress"] == 75
        finish_progress(tracker)
        assert snapshot(project)["progress"] == 75


def test_new_execution_resets_and_same_timestamp_new_run_does_not_resume(tmp_path):
    project = SimpleNamespace(data_dir=tmp_path)
    with track_node_progress(project, "node", scope=(17, "2026-12-11T10:00:00")):
        begin_roots(2)
        accept_root("a")
    with track_node_progress(project, "node", scope=(18, "2026-12-11T10:00:00")):
        assert snapshot(project)["progress"] == 0
        begin_roots(2)
        accept_root("a")
    with track_node_progress(project, "node", scope=(18, "2026-12-11T11:00:00")):
        assert snapshot(project)["progress"] == 0


def test_same_execution_accepts_stable_completed_units_when_pending_set_shrinks(tmp_path):
    project = SimpleNamespace(data_dir=tmp_path)
    scope = (17, "2026-12-11T10:00:00")
    with track_node_progress(project, "node", scope=scope):
        begin_roots(4)
        accept_root("scene:1")
        accept_root("scene:2")
    with track_node_progress(project, "node", scope=scope) as tracker:
        begin_roots(4)
        accept_root("scene:1")
        accept_root("scene:2")
        begin_roots(4)
        assert snapshot(project)["progress"] == 50
        assert tracker.total == 4


def test_nested_track_does_not_reset_task_context_or_accepted_units(tmp_path):
    project = SimpleNamespace(data_dir=tmp_path)
    with track_node_progress(project, "node", scope=(17, "2026-12-11T10:00:00")) as outer:
        begin_roots(2)
        with progress_root("a"):
            with track_node_progress(project, "node") as inner:
                assert outer is inner
                accepted_fraction(1, 2)
        assert snapshot(project)["progress"] == 25
        with pytest.raises(ValueError, match="units changed"):
            begin_roots(3)
        assert snapshot(project)["total"] == 2
        assert snapshot(project)["progress"] == 25


@pytest.mark.asyncio
async def test_rejected_commit_stays_unaccepted_across_retry(tmp_path):
    from app.services.plan_cinema.nodes import _run_in_batches

    project = SimpleNamespace(data_dir=tmp_path)
    scope = (17, "2026-12-11T10:00:00")

    async def worker(item):
        with progress_root("subcall"):
            accepted_fraction(1, 1)
        return {"value": item}

    async def commit(result):
        return result["value"] != 2

    for _ in range(2):
        with track_node_progress(project, "node", scope=scope) as tracker:
            await _run_in_batches([1, 2, 3], worker, commit, size=2, stagger=0)
            finish_progress(tracker)
        assert snapshot(project)["progress"] == 66
        assert snapshot(project)["done"] == 2


@pytest.mark.asyncio
async def test_pending_subset_keeps_all_scene_denominator_and_stable_keys(tmp_path):
    from app.services.plan_cinema.nodes import _run_in_batches

    project = SimpleNamespace(data_dir=tmp_path)
    scope = (17, "2026-12-11T10:00:00")

    async def worker(item):
        return item

    async def commit(result):
        return result["scene"]["id"] != "b"

    with track_node_progress(project, "node", scope=scope):
        await _run_in_batches([{"scene": {"id": "a"}}, {"scene": {"id": "b"}}],
                              worker, commit, size=1, stagger=0)
        assert snapshot(project)["progress"] == 50
    with track_node_progress(project, "node", scope=scope):
        await _run_in_batches([{"scene": {"id": "b"}}], worker, commit,
                              size=1, stagger=0, accepted_keys=["scene:a"])
        assert snapshot(project)["progress"] == 50
        assert snapshot(project)["total"] == 2
        assert snapshot(project)["fractions"] == {"scene:a": 1.0}


def test_authoritative_start_is_not_rejected_as_stale(tmp_path):
    from datetime import datetime

    project = SimpleNamespace(data_dir=tmp_path)
    started = datetime(2026, 12, 11, 10)
    with track_node_progress(project, "node", scope=(17, started.isoformat())):
        begin_roots(2)
        accept_root("a")
    node = SimpleNamespace(node_key="node", status="running", started_at=started)
    assert saved_progress(project, node)["progress"] == 50
    node.workflow_run_id = 18
    assert saved_progress(project, node) is None
