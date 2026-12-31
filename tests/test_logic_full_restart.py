from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import apply
from app.services.project_steps import _clear_logic_on_full_restart


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("node_key", "force_wipe", "cleared"),
    [("n_excel_gpt_pk_logic", True, True),
     ("n_excel_gpt_pk_logic", False, False),
     ("n_excel_gpt_pk_shots", True, False)],
)
async def test_full_restart_clears_only_logic(monkeypatch, node_key, force_wipe, cleared):
    frame = SimpleNamespace(attrs={"логика_сцены": {"таймлайн": [1]}, "речь": {"текст": "сохранить"}})
    load = AsyncMock(return_value=[frame])
    monkeypatch.setattr(apply, "load_scenes", load)
    session = SimpleNamespace(flush=AsyncMock())
    await _clear_logic_on_full_restart(session, object(), "excel_gpt", node_key, force_wipe)
    assert ("логика_сцены" not in frame.attrs) is cleared
    assert frame.attrs["речь"] == {"текст": "сохранить"}
    assert load.await_count == int(cleared)
    assert session.flush.await_count == int(cleared)
