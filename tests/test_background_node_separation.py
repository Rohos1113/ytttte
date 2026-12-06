from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.orchestrator.steps import generate_backgrounds
from app.services.plan_cinema import apply, backgrounds_render, nodes


@pytest.mark.asyncio
async def test_image_node_rejects_empty_cards_before_provider_call(monkeypatch):
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={}))
    render = AsyncMock()
    monkeypatch.setattr(backgrounds_render, "render_missing", render)
    with pytest.raises(RuntimeError, match="Нет карточек фонов"):
        await generate_backgrounds.run(SimpleNamespace(), SimpleNamespace(meta={}))
    render.assert_not_awaited()


def test_text_background_handler_never_calls_image_generation():
    import inspect

    text = inspect.getsource(nodes._run_backgrounds)
    assert "render_missing" not in text
    assert "render_one" not in text
    assert "PNG нарисовано" not in text
