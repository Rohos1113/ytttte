"""V2 shot images: parallel provider calls with reference-chain dependencies."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import image_prompt_refs_v2 as refs_v2
from app.services.plan_cinema import shots_render


def _card(shot_id: str, *, direction: str | None = None) -> dict:
    card = {
        "id": shot_id,
        "image_prompt": {
            "status": "ready",
            "start": {"prompt": "start"},
            "end": {"prompt": "end"},
        },
    }
    if direction is not None:
        card["съемка"] = {
            "начало": {"направление": direction},
            "конец": {"направление": direction},
        }
    return card


def _wire(monkeypatch, events: list[str], *, delay: float = 0.01):
    active = 0
    peak = 0

    async def resolve(session, project, card, phase="start"):
        await asyncio.sleep(0)
        return SimpleNamespace(
            prompt=f"{card['id']}-{phase}",
            refs=[],
            fingerprint=f"{card['id']}-{phase}",
            source_fingerprint="source",
        )

    async def render_one(
        session,
        project,
        *,
        shot_id,
        frame_number,
        prompt,
        refs,
        force,
        record,
        preserve_prompt,
    ):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        events.append(shot_id)
        await asyncio.sleep(delay)
        path = shots_render.shot_path(project, shot_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 64)
        active -= 1

    async def record(session, project, **kwargs):
        return None

    async def commit(session):
        return None

    monkeypatch.setattr(refs_v2, "resolve_card_refs", resolve)
    monkeypatch.setattr(shots_render, "render_one", render_one)
    monkeypatch.setattr(shots_render, "_record", record)
    monkeypatch.setattr(shots_render, "_commit_progress", commit)
    return lambda: peak


@pytest.mark.asyncio
async def test_v2_parallelizes_independent_cards_up_to_streams(tmp_path, monkeypatch):
    cards = [_card(f"S1-K{i}") for i in range(1, 5)]
    frame = SimpleNamespace(number=1, attrs={"кадры": cards})
    project = SimpleNamespace(id=6, data_dir=str(tmp_path), meta={"img_streams": 4})
    events: list[str] = []
    peak_of = _wire(monkeypatch, events, delay=0.02)

    result = await shots_render.render_v2_ordered(
        SimpleNamespace(flush=AsyncMock()),
        project,
        [frame],
    )

    assert result == (8, 0)
    assert peak_of() == 4
    assert events.index("S1-K1") < events.index("S1-K1-END")
    assert events.index("S1-K2") < events.index("S1-K2-END")


@pytest.mark.asyncio
async def test_v2_waits_for_reference_chain_dependencies(tmp_path, monkeypatch):
    cards = [_card("S1-K1", direction="На север"), _card("S1-K2", direction="На север")]
    frame = SimpleNamespace(number=1, attrs={"кадры": cards})
    project = SimpleNamespace(id=6, data_dir=str(tmp_path), meta={"img_streams": 4})
    events: list[str] = []
    peak_of = _wire(monkeypatch, events, delay=0.01)

    result = await shots_render.render_v2_ordered(
        SimpleNamespace(flush=AsyncMock()),
        project,
        [frame],
    )

    assert result == (4, 0)
    assert peak_of() == 1
    assert events == ["S1-K1", "S1-K1-END", "S1-K2", "S1-K2-END"]


@pytest.mark.asyncio
async def test_v2_retries_failed_frame_and_then_draws_end(tmp_path, monkeypatch):
    cards = [_card("S1-K1")]
    frame = SimpleNamespace(number=1, attrs={"кадры": cards})
    project = SimpleNamespace(id=6, data_dir=str(tmp_path), meta={"img_streams": 4})
    attempts: list[str] = []

    async def resolve(session, project, card, phase="start"):
        return SimpleNamespace(
            prompt=f"{card['id']}-{phase}",
            refs=[],
            fingerprint="fp",
            source_fingerprint="source",
        )

    async def render_one(session, project, *, shot_id, **kwargs):
        attempts.append(shot_id)
        if shot_id == "S1-K1" and attempts.count("S1-K1") == 1:
            raise RuntimeError("временная ошибка провайдера")
        path = shots_render.shot_path(project, shot_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 64)

    monkeypatch.setattr(refs_v2, "resolve_card_refs", resolve)
    monkeypatch.setattr(shots_render, "render_one", render_one)
    monkeypatch.setattr(shots_render, "_record", AsyncMock())
    monkeypatch.setattr(shots_render, "_commit_progress", AsyncMock())

    result = await shots_render.render_v2_ordered(
        SimpleNamespace(flush=AsyncMock()),
        project,
        [frame],
        force=True,
    )

    assert result == (2, 0)
    assert attempts.count("S1-K1") == 2
    assert attempts.index("S1-K1-END") > attempts.index("S1-K1")


@pytest.mark.asyncio
async def test_v2_independent_sides_run_in_parallel_but_pairs_stay_ordered(tmp_path, monkeypatch):
    cards = [_card("S1-K1", direction="На север"), _card("S1-K2", direction="На восток")]
    frame = SimpleNamespace(number=1, attrs={"кадры": cards})
    project = SimpleNamespace(id=6, data_dir=str(tmp_path), meta={"img_streams": 4})
    events: list[str] = []
    peak_of = _wire(monkeypatch, events, delay=0.02)

    result = await shots_render.render_v2_ordered(
        SimpleNamespace(flush=AsyncMock()),
        project,
        [frame],
    )

    assert result == (4, 0)
    assert peak_of() == 2
    assert events.index("S1-K1") < events.index("S1-K1-END")
    assert events.index("S1-K2") < events.index("S1-K2-END")
