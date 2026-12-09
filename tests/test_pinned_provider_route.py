"""Provider-only emergency routing cannot replace a pinned model or reasoning."""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from app.services.plan_cinema import nodes


@pytest.mark.asyncio
@pytest.mark.parametrize("model,api_model,forced,expected", [
    ("gpt-6.1-sol", "gpt-6.1-sol", "vibecode", "vibecode"),
    ("gpt-6.1-sol-pay52", "gpt-6.1-sol", "vibecode", "vibecode"),
    ("claude-opus-5-5-pay52", "claude-opus-5-5", "vibecode", "52pay"),
    ("gpt-6.1-sol", "gpt-6.1-sol", "kie", "52pay"),
])
async def test_pinned_emergency_provider_switch_keeps_same_model_and_reasoning(monkeypatch, tmp_path, model, api_model, forced, expected):
    from app.services import gpt_operator_client, shot_stream_context, vibecode_catalog
    from app.services.llm_override import current_override
    from app.settings import settings

    monkeypatch.setattr(settings, "plan_cinema_text_provider", forced)
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *_: (model, "xhigh"))
    monkeypatch.setattr(nodes, "node_model_pinned", lambda *_: True)
    monkeypatch.setattr(vibecode_catalog, "find_model", lambda *_: {"provider": "52pay", "api_model": api_model})
    monkeypatch.setattr(shot_stream_context, "shotstream", lambda *_a, **_kw: nullcontext())
    observed = []

    async def fake_operator(**_kwargs):
        observed.append(current_override())
        return SimpleNamespace(reply_text="safe result")

    monkeypatch.setattr(gpt_operator_client, "run_operator_api", fake_operator)
    assert await nodes._ask_text(SimpleNamespace(id=4, data_dir=tmp_path), "node", "empty room", "task") == "safe result"
    assert len(observed) == 1
    assert observed[0].provider == expected
    assert observed[0].model_id == model
    assert observed[0].reasoning_effort == "xhigh"
