"""Camera compatibility node validates all current Shots and never calls LLM."""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import camera_planning, nodes
from app.services.plan_cinema.shot_camera import camera_plan_from_attrs

spec = importlib.util.spec_from_file_location("unified_filming_fixture", Path(__file__).with_name("test_shot_filming.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


def setup(monkeypatch, tmp_path, frames):
    apply = SimpleNamespace(load_scenes=AsyncMock(return_value=frames),
                            load_characters=AsyncMock(return_value={r["id"]: r for r in fixture.REGISTRY}),
                            write_scene_attrs=AsyncMock(), save_artifact=Mock(return_value=tmp_path / "camera.json"))
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_scene_dict", lambda f: {"id": f.id, "номер": f.number})
    ask = AsyncMock(side_effect=AssertionError("Camera no longer calls a model"))
    monkeypatch.setattr(nodes, "_ask_text", ask)
    monkeypatch.setattr(nodes, "_read_master", Mock(side_effect=AssertionError("No camera prompt")))
    return apply, ask, SimpleNamespace(commit=AsyncMock()), SimpleNamespace(id=4, data_dir=tmp_path)


async def test_camera_publishes_fresh_shots_projection_without_model_or_checkpoint(monkeypatch, tmp_path):
    frame = SimpleNamespace(id="scene1", number=1, attrs={"кадры": [fixture.shot()], "постановка_камеры": {"source_key": "STALE"}})
    before = copy.deepcopy(frame.attrs)
    apply, ask, session, project = setup(monkeypatch, tmp_path, [frame])
    result = await camera_planning.run_camera(session, project, node_key="camera")
    ask.assert_not_awaited()
    apply.write_scene_attrs.assert_awaited_once_with(session, project, "scene1", {"постановка_камеры": camera_plan_from_attrs(frame.attrs, fixture.REGISTRY)})
    session.commit.assert_awaited_once()
    assert frame.attrs == before
    assert result.output_paths == [tmp_path / "camera.json"]
    assert not (tmp_path / "camera-received").exists()


async def test_camera_validates_every_scene_before_first_write(monkeypatch, tmp_path):
    valid = SimpleNamespace(id="scene1", number=1, attrs={"кадры": [fixture.shot()]})
    invalid = SimpleNamespace(id="scene2", number=2, attrs={"кадры": [{"id": "S2-K1"}]})
    apply, ask, session, project = setup(monkeypatch, tmp_path, [valid, invalid])
    with pytest.raises(ValueError, match="перезапустите Шоты"):
        await camera_planning.run_camera(session, project, node_key="camera")
    ask.assert_not_awaited()
    apply.write_scene_attrs.assert_not_awaited()
    apply.save_artifact.assert_not_called()
    session.commit.assert_not_awaited()


async def test_camera_cannot_use_old_plan_when_filming_missing(monkeypatch, tmp_path):
    frame = SimpleNamespace(id="scene1", number=1, attrs={"кадры": [{"id": "S1-K1"}], "постановка_камеры": {"source_key": "OLD", "шоты": []}})
    apply, ask, session, project = setup(monkeypatch, tmp_path, [frame])
    with pytest.raises(ValueError, match="перезапустите Шоты"):
        await camera_planning.run_camera(session, project, node_key="camera")
    ask.assert_not_awaited()
    apply.write_scene_attrs.assert_not_awaited()
