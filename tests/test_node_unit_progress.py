import json
from types import SimpleNamespace

import pytest

from app.services.adaptive_batching import adaptive_ordered_batches
from app.services.node_progress import (
    accept_root,
    begin_roots,
    finish_progress,
    progress_path,
    progress_root,
    saved_progress,
    track_node_progress,
)


def project(tmp_path):
    return SimpleNamespace(data_dir=tmp_path, id=1)


def snapshot(p):
    return json.loads(progress_path(p, "node").read_text())


@pytest.mark.asyncio
async def test_recursive_uneven_splits_failed_sibling_and_cached_resume(tmp_path):
    p = project(tmp_path)
    fail = True

    class TooLong(Exception):
        context = {"error_kind": "provider_response_too_long"}

    async def call(units, prior):
        if len(units) > 1:
            raise TooLong()
        if units == [4] and fail:
            raise RuntimeError("interrupted")
        return units

    with track_node_progress(p, "node"):
        begin_roots(2)
        with progress_root("first"):
            with pytest.raises(RuntimeError, match="interrupted"):
                await adaptive_ordered_batches([1, 2, 3, 4, 5], call=call, checkpoint_dir=tmp_path / "parts")
        assert snapshot(p)["done"] == pytest.approx(0.6)
        assert snapshot(p)["progress"] == 30
        accept_root("second")
        assert snapshot(p)["progress"] == 80
    fail = False
    with track_node_progress(p, "node") as tracker:
        begin_roots(2)
        with progress_root("first"):
            assert await adaptive_ordered_batches([1, 2, 3, 4, 5], call=call, checkpoint_dir=tmp_path / "parts")
        assert snapshot(p)["progress"] == 50
        accept_root("first")
        assert snapshot(p)["progress"] == 50
        accept_root("second")
        assert snapshot(p)["progress"] == 99
        finish_progress(tracker)
        assert snapshot(p)["progress"] == 100


def test_unbatched_done_and_pending_reset(tmp_path):
    p = project(tmp_path)
    with track_node_progress(p, "node") as tracker:
        finish_progress(tracker)
    node = SimpleNamespace(node_key="node", status="done", started_at=None)
    assert saved_progress(p, node)["progress"] == 100
    node.status = "pending"
    assert saved_progress(p, node) is None


def test_completed_batch_does_not_hide_rejected_jobs(tmp_path):
    p = project(tmp_path)
    with track_node_progress(p, "node") as tracker:
        begin_roots(3)
        accept_root("one")
        finish_progress(tracker)
    assert snapshot(p)["progress"] == 33


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [{"size": 1}, {"size": 2}, {"size": 2, "rolling": True},
                                 {"size": 2, "commit_as_completed": True}])
async def test_batch_coordinator_counts_only_accepted_commits(tmp_path, mode):
    from app.services.plan_cinema.nodes import _run_in_batches
    p = project(tmp_path)

    async def worker(item):
        async def call(units, prior):
            return units
        # Completed subcalls must not bypass a rejected final commit.
        await adaptive_ordered_batches([item], call=call)
        await adaptive_ordered_batches([item], call=call)
        return {"value": item}

    async def commit(result):
        return result["value"] != 2

    with track_node_progress(p, "node") as tracker:
        await _run_in_batches([1, 2, 3], worker, commit, stagger=0, **mode)
        finish_progress(tracker)
    assert snapshot(p)["progress"] == 66


@pytest.mark.asyncio
async def test_run_projection_preserves_orm_and_failed_progress(tmp_path):
    from datetime import datetime

    from app.services.node_progress import project_run_progress
    p = project(tmp_path)
    now = datetime.utcnow()
    node = SimpleNamespace(id=1, workflow_run_id=1, node_key="node", node_type="excel_gpt",
                           status="failed", progress=0, progress_text=None, error="interrupted",
                           hitl_request_id=None, attempts=1, started_at=None, finished_at=None,
                           updated_at=now, meta={})
    run = SimpleNamespace(id=1, workflow_id=1, project_id=1, status="running",
                          started_at=None, finished_at=None, created_at=now, updated_at=now,
                          nodes_snapshot=[], edges_snapshot=[], node_runs=[node])
    with track_node_progress(p, "node"):
        begin_roots(4)
        accept_root("one")
    detail = await project_run_progress(None, p, run)
    assert detail.node_runs[0].progress == 25
    assert detail.node_runs[0].meta["unit_progress"]["done"] == 1
    assert node.progress == 0
    assert node.meta == {}


@pytest.mark.asyncio
async def test_unscoped_multiple_calls_do_not_complete_node(tmp_path):
    p = project(tmp_path)

    async def call(units, prior):
        return units

    with track_node_progress(p, "node"):
        await adaptive_ordered_batches([1, 2], call=call)
        await adaptive_ordered_batches([3, 4], call=call)
        assert snapshot(p)["done"] == 0


@pytest.mark.asyncio
async def test_nested_batches_do_not_credit_parent_before_acceptance(tmp_path):
    p = project(tmp_path)

    async def inner(units, prior):
        return units

    async def outer(units, prior):
        await adaptive_ordered_batches([1, 2], call=inner)
        raise RuntimeError("outer validation failed")

    with track_node_progress(p, "node"):
        begin_roots(2)
        with progress_root("first"):
            with pytest.raises(RuntimeError):
                await adaptive_ordered_batches([1, 2], call=outer)
        assert snapshot(p)["done"] == 0


def test_media_codes_variations_and_disk_frames(tmp_path):
    from app.services.node_progress import (
        _character_codes,
        _ready_frames,
        _ready_reference_pairs,
        _variation_pairs,
    )
    assert _character_codes({"C01": {}}) == {"C01"}
    assert _character_codes([{"id": "c01"}, {"code": "c02"}, "c03"]) == {"c01", "c02", "c03"}
    targets = _variation_pairs(2, [2, 1])
    assert targets == {(1, 1), (1, 2), (2, 1)}
    path = tmp_path / "ready.png"
    path.write_bytes(b"x" * 64)
    artifacts = [SimpleNamespace(kind="hero", path=path, meta=meta) for meta in [
        {"hero_index": 1}, {"hero_index": 1, "variation_index": 2},
        {"hero_index": 1, "variation_index": 2}, {}, {"hero_index": 99},
    ]]
    assert _ready_reference_pairs(artifacts, "hero", "hero_index", targets) == 2
    p = project(tmp_path)
    (tmp_path / "scenes").mkdir()
    (tmp_path / "scenes/frame_001_abc.png").write_bytes(b"x" * 64)
    (tmp_path / "scenes/frame_002_s2_abc.png").write_bytes(b"x" * 64)
    frames = [SimpleNamespace(id=n, number=n) for n in [1, 2]]
    assert _ready_frames(p, frames, [], "image", video=False) == 1


def test_items_progress_counts_ready_files_without_artifacts(tmp_path):
    from app.services.node_progress import _ready_item_files

    p = project(tmp_path)
    (tmp_path / "items").mkdir()
    (tmp_path / "items/predmet1_abc.png").write_bytes(b"x" * 64)
    (tmp_path / "items/predmet2_abc.png").write_bytes(b"x" * 4)
    (tmp_path / "items/predmet3_abc.png.json").write_bytes(b"x" * 64)
    assert _ready_item_files(p, {(1, 1), (2, 1), (3, 1)}) == {(1, 1)}
