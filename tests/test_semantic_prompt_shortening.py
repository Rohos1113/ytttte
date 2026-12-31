"""Offline semantic shortening contract tests: no model/network calls."""
import copy
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import nodes
from app.services.plan_cinema.direct_prompt_node import LIMIT, finalize
from app.services.plan_cinema.prompt_shortening import MAX_ATTEMPTS, shorten_prompt, verified_shortening


def source():
    return {"required_text": ["Камера неподвижна. c01 слева, видны руки."],
            "visible_characters": [{"code": "c01"}], "shot_data": {"positive_frame_only": True}}


def original(state):
    return "КАДР: " + "Избыточное повторение. " * 260 + state["required_text"][0] + " Хвост: красная чашка."


async def test_exact_limit_no_model_call(monkeypatch):
    state = {"visible_characters": [], "required_text": []}
    overhead = len(finalize("x", state, {}, "")) - 1
    body = "x" * (LIMIT - overhead)
    ask = AsyncMock()
    monkeypatch.setattr(nodes, "_ask_json", ask)
    prompt, evidence = await shorten_prompt(None, "n", body, state, {})
    assert len(prompt) == LIMIT and evidence is None
    ask.assert_not_awaited()


async def test_semantic_rewrite_preserves_suffix_source_and_bound_evidence(monkeypatch):
    state = source()
    untouched = copy.deepcopy(state)
    compact = "КАДР: c01 слева с видимыми руками; статичная камера; красная чашка."
    ask = AsyncMock(side_effect=[{"body": compact}, {"equivalent": True, "requirements": [True], "issues": []}])
    monkeypatch.setattr(nodes, "_ask_json", ask)
    prompt, evidence = await shorten_prompt(None, "n", original(state), state, {"предметы": ["p01"]})
    assert state == untouched and len(prompt) <= LIMIT
    assert prompt.startswith(compact) and "Image 2 — внешность c01" in prompt and "Image 3 — предмет p01" in prompt
    assert prompt.endswith("Без текста, сеток и панелей.")
    state["prompt"] = prompt
    contract = {"semantic_shortening": {"start": evidence}}
    assert verified_shortening(contract, "start", state)
    state["prompt"] += "tampered"
    assert not verified_shortening(contract, "start", state)
    state["prompt"] = prompt
    state["required_text"].append("новый факт")
    assert not verified_shortening(contract, "start", state)


async def test_semantic_loss_repairs_from_full_original(monkeypatch):
    state = source()
    ask = AsyncMock(side_effect=[
        {"body": "КАДР: c01 слева."}, {"equivalent": False, "requirements": [False], "issues": ["потеря хвоста"]},
        {"body": "КАДР: c01 слева, руки видны; камера статична; красная чашка."},
        {"equivalent": True, "requirements": [True], "issues": []},
    ])
    monkeypatch.setattr(nodes, "_ask_json", ask)
    prompt, evidence = await shorten_prompt(None, "n", original(state), state, {})
    assert evidence["attempts"] == 2 and "красная чашка" in prompt
    assert "Хвост: красная чашка" in ask.await_args_list[2].args[2]
    assert "потеря хвоста" in ask.await_args_list[2].args[2]


@pytest.mark.parametrize("mode", ["too_long", "truncated", "missing_fact"])
async def test_bounded_fail_closed_never_publishes_cut_or_unverified_text(monkeypatch, mode):
    state = source()
    body = original(state)
    if mode == "too_long":
        candidate = "КАДР: c01 " + "лишнее " * 1000
    elif mode == "truncated":
        candidate = body[:100]
    else:
        candidate = "КАДР: c01 у окна."
    async def ask(_p, _n, request, _a):
        if request.startswith("НЕЗАВИСИМАЯ"):
            return {"equivalent": False, "requirements": [False], "issues": ["lost facts"]}
        return {"body": candidate}
    mock = AsyncMock(side_effect=ask)
    monkeypatch.setattr(nodes, "_ask_json", mock)
    with pytest.raises(ValueError, match="ничего не обрезано"):
        await shorten_prompt(None, "n", body, state, {})
    assert mock.await_count <= MAX_ATTEMPTS * 2
    assert "prompt" not in state
