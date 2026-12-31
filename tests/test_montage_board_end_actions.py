"""END-кадры должны иметь те же regen/upload/delete-ручки, что и START."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import Artifact, ArtifactKind, Frame
from app.services.plan_cinema import image_prompt_refs_v2, shots_render

pytest_plugins = ["tests.action_layer_support"]


def _card() -> dict:
    return {
        "id": "S1-K1",
        "активен": True,
        "промт_картинки": "START LEGACY",
        "промт_картинки_конец": "END LEGACY",
        "image_prompt": {
            "version": 2,
            "status": "ready",
            "reasons": [],
            "source_fingerprint": "src",
            "start": {"prompt": "START PROMPT"},
            "end": {"prompt": "END PROMPT"},
        },
    }


async def _project_with_end_card(env) -> int:
    pid = await env.add_project(frames=1)
    async with env.factory() as session:
        frame = (await session.execute(
            select(Frame).where(Frame.project_id == pid, Frame.number == 1)
        )).scalars().one()
        frame.attrs = {"кадры": [_card()]}
        await session.commit()
    return pid


@pytest.mark.asyncio
async def test_upload_and_delete_refresh_end_artifact(env, monkeypatch):
    pid = await _project_with_end_card(env)
    url = f"/api/projects/{pid}/montage-board/shot-image-upload?frame_number=1&shot_id=S1-K1-END"
    response = await env.client.post(url, files={"file": ("end.png", b"x" * 128, "image/png")})
    assert response.status_code == 200, response.text
    assert response.json()["shot_id"] == "S1-K1-END"

    async with env.factory() as session:
        rows = (await session.execute(select(Artifact).where(
            Artifact.project_id == pid, Artifact.kind == ArtifactKind.scene_image
        ))).scalars().all()
        assert [row.meta.get("shot_id") for row in rows] == ["S1-K1-END"]

    delete_url = f"/api/projects/{pid}/montage-board/shot-image-delete?frame_number=1&shot_id=S1-K1-END"
    response = await env.client.post(delete_url)
    assert response.status_code == 200, response.text
    assert response.json()["shot_id"] == "S1-K1-END"

    async with env.factory() as session:
        rows = (await session.execute(select(Artifact).where(
            Artifact.project_id == pid, Artifact.kind == ArtifactKind.scene_image
        ))).scalars().all()
        assert rows == []


@pytest.mark.asyncio
async def test_regen_end_uses_end_phase_and_target(env, monkeypatch):
    pid = await _project_with_end_card(env)
    calls: dict = {}

    async def fake_resolve(session, project, card, *, phase="start"):
        calls["phase"] = phase
        return SimpleNamespace(prompt="END PROMPT", refs=[], fingerprint="fp", source_fingerprint="src")

    async def fake_render(session, project, *, shot_id, frame_number, prompt, refs, force=False, **kwargs):
        calls.update(shot_id=shot_id, frame_number=frame_number, prompt=prompt, force=force, options=kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(image_prompt_refs_v2, "resolve_card_refs", fake_resolve)
    monkeypatch.setattr(shots_render, "render_one", fake_render)
    url = f"/api/projects/{pid}/montage-board/shot-image-regen?frame_number=1&shot_id=S1-K1-END"
    response = await env.client.post(url)
    assert response.status_code == 200, response.text
    assert response.json()["shot_id"] == "S1-K1-END"
    assert calls["phase"] == "end"
    assert calls["shot_id"] == "S1-K1-END"
    assert calls["prompt"] == "END PROMPT"
    assert calls["force"] is True
