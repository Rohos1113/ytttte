"""Shot generation respects project streams without sharing AsyncSession operations."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import img_streams, outsee_retry
from app.services.plan_cinema import image_prompt_refs_v2 as refs_v2
from app.services.plan_cinema import shots_render


@pytest.mark.asyncio
@pytest.mark.parametrize("streams,override,expected", [(0, None, 0), (1, None, 1), (2, None, 2),
                                                        (4, None, 4), (1, 2, 2), (4, 0, 0)])
async def test_shot_provider_concurrency(tmp_path, monkeypatch, streams, override, expected):
    project = SimpleNamespace(id=6, data_dir=tmp_path, meta={"outsee_streams": streams})
    cards = [{"id": f"S1-K{i}", "image_prompt": {"status": "ready"}} for i in range(8)]
    frames = [SimpleNamespace(number=1, attrs={"кадры": cards})]
    session = SimpleNamespace(flush=AsyncMock())
    active = peak = db_active = 0
    slot_active = 0
    calls = []
    started = asyncio.Event()

    @asynccontextmanager
    async def slot():
        nonlocal slot_active
        slot_active += 1
        try:
            yield
        finally:
            slot_active -= 1

    async def db_operation(*args, **kwargs):
        nonlocal db_active
        db_active += 1
        assert db_active == 1, "shared session operations overlap"
        await asyncio.sleep(0)
        db_active -= 1

    async def resolve(session, project, card):
        await db_operation()
        return SimpleNamespace(prompt=card["id"], refs=[], fingerprint=card["id"], source_fingerprint="source")

    async def generate(*args, **kwargs):
        nonlocal active, peak
        assert slot_active > 0
        calls.append(kwargs["prompt"])
        active += 1
        peak = max(peak, active)
        if active == expected:
            started.set()
        await asyncio.wait_for(started.wait(), timeout=3)
        await asyncio.sleep(0)
        kwargs["out_path"].write_bytes(b"x" * 64)
        active -= 1

    monkeypatch.setenv("SHOTS_CONCURRENCY", "3")
    monkeypatch.setattr(img_streams, "acquire_image_slot", slot)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", generate)
    monkeypatch.setattr(refs_v2, "resolve_card_refs", resolve)
    monkeypatch.setattr(refs_v2, "validate_reference_transport", lambda *a, **k: None)
    monkeypatch.setattr(shots_render, "_model_settings", lambda p: dict(
        aspect_slug="16:9", model_slug="test", resolution_slug="test", quality_slug="test"))
    monkeypatch.setattr(shots_render, "_record", db_operation)
    monkeypatch.setattr(shots_render, "_commit_progress", db_operation)
    result = await shots_render.render_missing(session, project, frames, concurrency=override)
    assert peak == expected
    assert result == ((8, 0) if expected else (0, 0))
    assert len(calls) == (8 if expected else 0)
    assert bool(project.meta.get("shot_render_failures")) is (expected == 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("streams,expected", [(1, 1), (2, 2), (4, 4)])
async def test_end_shot_provider_concurrency(tmp_path, monkeypatch, streams, expected):
    project = SimpleNamespace(id=6, data_dir=tmp_path, meta={"outsee_streams": streams})
    cards = [{"id": f"S1-K{i}", "image_prompt": {
        "status": "ready", "end": {"prompt": "end"}}} for i in range(8)]
    frames = [SimpleNamespace(number=1, attrs={"кадры": cards})]
    session = SimpleNamespace(flush=AsyncMock())
    active = peak = db_active = slot_active = 0
    started = asyncio.Event()

    @asynccontextmanager
    async def slot():
        nonlocal slot_active
        slot_active += 1
        try:
            yield
        finally:
            slot_active -= 1

    async def db_operation(*args, **kwargs):
        nonlocal db_active
        db_active += 1
        assert db_active == 1, "shared session operations overlap"
        await asyncio.sleep(0)
        db_active -= 1

    async def resolve(session, project, card, phase="start"):
        await db_operation()
        assert phase == "end"
        return SimpleNamespace(prompt="end", refs=[], fingerprint=card["id"] + "-end",
                               source_fingerprint="source")

    async def generate(*args, **kwargs):
        nonlocal active, peak
        assert slot_active > 0
        active += 1
        peak = max(peak, active)
        if active == expected:
            started.set()
        await asyncio.wait_for(started.wait(), timeout=3)
        await asyncio.sleep(0)
        kwargs["out_path"].write_bytes(b"x" * 64)
        active -= 1

    monkeypatch.setattr(img_streams, "acquire_image_slot", slot)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", generate)
    monkeypatch.setattr(refs_v2, "resolve_card_refs", resolve)
    monkeypatch.setattr(refs_v2, "validate_reference_transport", lambda *a, **k: None)
    monkeypatch.setattr(shots_render, "_model_settings", lambda p: dict(
        aspect_slug="16:9", model_slug="test", resolution_slug="test", quality_slug="test"))
    monkeypatch.setattr(shots_render, "_record", db_operation)
    monkeypatch.setattr(shots_render, "_commit_progress", db_operation)
    assert await shots_render.render_end_missing(session, project, frames) == (8, 0)
    assert peak == expected


@pytest.mark.asyncio
async def test_zero_streams_keeps_existing_images(tmp_path, monkeypatch):
    project = SimpleNamespace(id=6, data_dir=tmp_path, meta={"img_streams": 0})
    path = shots_render.shot_path(project, "S1-K1")
    path.parent.mkdir()
    path.write_bytes(b"x" * 64)
    frames = [SimpleNamespace(number=1, attrs={"кадры": [
        {"id": "S1-K1", "промт_картинки": "existing"}]})]
    generate = AsyncMock(side_effect=AssertionError("provider forbidden"))
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", generate)
    monkeypatch.setattr(shots_render, "_record", AsyncMock())
    monkeypatch.setattr(shots_render, "_commit_progress", AsyncMock())
    assert await shots_render.render_missing(SimpleNamespace(flush=AsyncMock()), project, frames) == (0, 1)
    generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_render_one_waits_for_shared_provider_slot(tmp_path, monkeypatch):
    from app.services import create_jobs

    project = SimpleNamespace(id=6, data_dir=tmp_path, meta={"outsee_streams": 2})
    shared = asyncio.Semaphore(1)
    generated = asyncio.Event()

    async def generate(*args, **kwargs):
        generated.set()
        kwargs["out_path"].write_bytes(b"x" * 64)

    monkeypatch.setattr(create_jobs, "_semaphore", lambda provider: shared)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", generate)
    monkeypatch.setattr(shots_render, "_model_settings", lambda p: dict(
        aspect_slug="16:9", model_slug="test", resolution_slug="test", quality_slug="test"))
    await shared.acquire()
    task = asyncio.create_task(shots_render.render_one(
        None, project, shot_id="S1-K1", frame_number=1, prompt="test", refs=[], record=False))
    try:
        await asyncio.sleep(0)
        assert not generated.is_set()
    finally:
        shared.release()
        await asyncio.wait_for(task, timeout=3)
    assert generated.is_set()
