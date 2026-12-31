from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import ArtifactKind
from app.services import db_v2, node_progress
from app.services.plan_cinema import shots_render


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "queued", "running", "failed", "done"])
async def test_image_progress_uses_accepted_work_after_stop(monkeypatch, tmp_path, status):
    frame = SimpleNamespace(id=1, number=1, attrs={"кадры": [{"id": "S1-K1", "image_prompt": {}}]})
    node = SimpleNamespace(node_key="images", node_type="images", status=status, meta={}, progress=0)
    project = SimpleNamespace(id=1, data_dir=tmp_path)
    session = SimpleNamespace(scalars=AsyncMock(side_effect=[
        SimpleNamespace(all=lambda: [frame]),
        SimpleNamespace(all=lambda: []),
        SimpleNamespace(all=lambda: []),
    ]))
    monkeypatch.setattr(db_v2, "frame_is_archived", lambda frame: False)
    monkeypatch.setattr(shots_render, "iter_shot_cards", lambda frames: [(1, frame.attrs["кадры"][0])])
    accepted = AsyncMock(return_value=(31, 186))
    monkeypatch.setattr(node_progress, "_accepted_image_progress", accepted)

    await node_progress._media_progress(session, project, SimpleNamespace(node_runs=[node]))

    assert node.progress == 16
    assert node.progress_text == "Принято изображений: 31/186"
    assert node.meta["unit_progress"] == {"done": 31, "total": 186, "kind": "media"}
    accepted.assert_awaited_once()


@pytest.mark.asyncio
async def test_skipped_image_node_does_not_project_progress():
    node = SimpleNamespace(node_type="images", status="skipped")
    session = SimpleNamespace(scalars=AsyncMock())
    await node_progress._media_progress(session, SimpleNamespace(), SimpleNamespace(node_runs=[node]))
    session.scalars.assert_not_awaited()


@pytest.mark.asyncio
async def test_media_progress_reuses_preloaded_frames_and_artifacts(monkeypatch, tmp_path):
    frame = SimpleNamespace(id=1, number=1, attrs={"кадры": [{"id": "S1-K1", "image_prompt": {}}]})
    node = SimpleNamespace(node_key="images", node_type="images", status="running", meta={}, progress=0)
    project = SimpleNamespace(id=1, data_dir=tmp_path)
    # Единственный запрос — Entity для входов «Картинок»; кадры/артефакты уже
    # переданы, поэтому session.scalars вызывается один раз, а не дважды.
    session = SimpleNamespace(scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [])))
    monkeypatch.setattr(shots_render, "iter_shot_cards", lambda frames: [(1, frame.attrs["кадры"][0])])
    accepted = AsyncMock(return_value=(1, 4))
    monkeypatch.setattr(node_progress, "_accepted_image_progress", accepted)

    await node_progress._media_progress(
        session,
        project,
        SimpleNamespace(node_runs=[node]),
        frames=[frame],
        artifacts=[],
    )

    assert session.scalars.await_count == 1
    accepted.assert_awaited_once()
    assert node.progress == 25


@pytest.mark.asyncio
async def test_run_projection_can_use_fast_image_count_without_validation(monkeypatch, tmp_path):
    card = {"id": "S1-K1", "image_prompt": {"status": "ready", "source_fingerprint": "source"}}
    frame = SimpleNamespace(id=1, number=1, attrs={"кадры": [card]})
    node = SimpleNamespace(node_key="images", node_type="images", status="running", meta={}, progress=0)
    project = SimpleNamespace(id=1, data_dir=tmp_path)
    output = shots_render.shot_path(project, "S1-K1")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"image" * 20)
    artifact = SimpleNamespace(
        kind=ArtifactKind.scene_image,
        path=str(output),
        meta={"shot_id": "S1-K1", "fingerprint": "v2:current"},
    )
    session = SimpleNamespace(scalars=AsyncMock())
    accepted = AsyncMock()
    monkeypatch.setattr(node_progress, "_accepted_image_progress", accepted)
    monkeypatch.setattr(shots_render, "iter_shot_cards", lambda frames: [(1, card)])

    await node_progress._media_progress(
        session,
        project,
        SimpleNamespace(node_runs=[node]),
        frames=[frame],
        artifacts=[artifact],
        fast_images=True,
    )

    accepted.assert_not_awaited()
    session.scalars.assert_not_awaited()
    assert node.progress == 100
    assert node.progress_text == "Принято изображений: 1/1"
