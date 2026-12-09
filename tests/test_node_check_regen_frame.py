"""Frame check regeneration targets the requested shot without touching others."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import node_check_regen as regen
from app.services.plan_cinema import shots_render


@pytest.fixture
def frame_regen(monkeypatch):
    cards = [{"id": f"S1-K{i}", "промт_картинки": f"original {i}"} for i in range(1, 5)]
    frame = SimpleNamespace(attrs={"кадры": cards})
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: frame)))
    commit = AsyncMock()
    render = AsyncMock(return_value=Path("fake-shot.png"))
    monkeypatch.setattr(regen, "commit_with_retry", commit)
    monkeypatch.setattr(shots_render, "render_one", render)
    monkeypatch.setattr(shots_render, "_ref_files", lambda project, card: [])
    return frame, session, SimpleNamespace(id=7), commit, render


@pytest.mark.parametrize("suffix,index", [("S1-K1", 0), ("S1-K2", 1), ("2", 1)])
async def test_frame_regen_updates_only_requested_shot(frame_regen, suffix, index):
    frame, session, project, commit, render = frame_regen
    before = deepcopy(frame.attrs)
    result = await regen._regen_frame(session, project, f"1-{suffix}", "corrected")
    expected = deepcopy(before)
    expected["кадры"][index]["промт_картинки"] = "corrected"
    assert frame.attrs == expected
    assert result == Path("fake-shot.png")
    assert render.await_args.kwargs["shot_id"] == f"S1-K{index + 1}"
    assert render.await_args.kwargs["prompt"] == "corrected"
    assert commit.await_count == 2


@pytest.mark.parametrize("suffix", ["S1-K99", "unknown", "0", "5", "-1", "s2", ""])
async def test_unknown_shot_fails_before_write_or_render(frame_regen, suffix):
    frame, session, project, commit, render = frame_regen
    before = deepcopy(frame.attrs)
    with pytest.raises(RuntimeError, match="шот"):
        await regen._regen_frame(session, project, f"1-{suffix}", "must not save")
    assert frame.attrs == before
    commit.assert_not_awaited()
    render.assert_not_awaited()
