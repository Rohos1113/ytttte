import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.reset_step import _preserve_locations_on_rerun, _wipe_location_artifacts, clear_step_outputs_for_rerun


@pytest.mark.asyncio
async def test_loc_force_wipe_removes_pngs_but_preserves_passport(tmp_path, monkeypatch):
    from app import settings
    monkeypatch.setattr(settings.settings, "data_dir", tmp_path)
    root = tmp_path / "backgrounds" / "topdown"
    root.mkdir(parents=True)
    png = root / "loc_x.png"; manifest = root / "loc_x.json"
    png.write_bytes(b"png"); manifest.write_text("{}", encoding="utf-8")
    (tmp_path / "spatial-layout-v1.json").write_text(json.dumps({"source_key":"accepted", "plan":{"locations":{"x":{"id":"x","description":"passport"}}}}), encoding="utf-8")
    project = SimpleNamespace(id=3, data_dir=tmp_path, meta={})
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
    session = SimpleNamespace(flush=AsyncMock(), execute=AsyncMock(return_value=result))
    summary = await clear_step_outputs_for_rerun(session, project, "loc", force_wipe=True)
    assert summary["loc"]["files"] >= 2
    assert not png.exists() and not manifest.exists()
    assert (tmp_path / "spatial-layout-v1.json").exists()
    assert project.meta.get("locations_retry_run") is None


@pytest.mark.asyncio
async def test_loc_resume_does_not_wipe(tmp_path, monkeypatch):
    from app import settings
    monkeypatch.setattr(settings.settings, "data_dir", tmp_path)
    root = tmp_path / "backgrounds" / "topdown"; root.mkdir(parents=True)
    png=root/'loc_x.png';png.write_bytes(b"png")
    project=SimpleNamespace(id=3,data_dir=tmp_path,meta={})
    session=SimpleNamespace(flush=AsyncMock())
    summary=await clear_step_outputs_for_rerun(session,project,"loc",force_wipe=False)
    assert summary=={}
    assert png.exists()
