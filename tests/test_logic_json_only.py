from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import adaptive_semantic, nodes


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ['{"таймлайн": [], "произвольное": true}', '```json\n{"таймлайн": []}\n```'])
async def test_logic_accepts_complete_json_without_review(monkeypatch, text):
    ask = AsyncMock(return_value=text)
    monkeypatch.setattr(nodes, "_ask_text", ask)
    monkeypatch.setattr(nodes, "_logic_problems", lambda *args: pytest.fail("unexpected validation"))
    monkeypatch.setattr(nodes, "_read_group_prompt", lambda *args: pytest.fail("unexpected review"))
    result = await adaptive_semantic.scene_logic(SimpleNamespace(), "logic", {}, {}, [], "{{СЦЕНА}}", "", "")
    assert result["таймлайн"] == []
    assert ask.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        '{"таймлайн": []}}',
        '{"таймлайн": []}``',
        '{"таймлайн": []} лишний хвост',
        '{"логика": {"таймлайн": []}}}',
        'Вот JSON:\n```json\n{"таймлайн": []}\n```\n{}',
    ],
)
async def test_logic_accepts_json_with_trailing_noise(monkeypatch, text):
    ask = AsyncMock(return_value=text)
    monkeypatch.setattr(nodes, "_ask_text", ask)
    monkeypatch.setattr(nodes, "_logic_problems", lambda *args: pytest.fail("unexpected validation"))
    monkeypatch.setattr(nodes, "_read_group_prompt", lambda *args: pytest.fail("unexpected review"))
    result = await adaptive_semantic.scene_logic(SimpleNamespace(), "logic", {}, {}, [], "{{СЦЕНА}}", "", "")
    assert result["таймлайн"] == []
    assert ask.await_count == 1


@pytest.mark.asyncio
async def test_logic_rejects_truncated_json(monkeypatch):
    monkeypatch.setattr(nodes, "_ask_text", AsyncMock(return_value='{"таймлайн": ['))
    with pytest.raises(RuntimeError, match="полным JSON"):
        await adaptive_semantic.scene_logic(SimpleNamespace(), "logic", {}, {}, [], "", "", "")
