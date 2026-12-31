"""«Редакция рассуждением» шота: GPT переписывает промт ровно выбранного шота,
промт сохраняется в attrs["кадры"] (start/end), затем перерисовывается его PNG."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Frame, Project
from app.services.montage_board_apply import (
    _IMAGE_OP_TYPES,
    _run_op_with_short_sessions,
    order_montage_pending_ops,
)
from app.services.montage_board_meta import normalize_queue_ops, slot_key_from_op

_PROJECT_ID = 1414


def _card(
    shot_id: str,
    *,
    start: str,
    end: str,
    action: str,
    vo: str,
) -> dict[str, Any]:
    return {
        "id": shot_id,
        "действие": action,
        "закадр": vo,
        "image_prompt": {
            "start": {
                "prompt": start,
                "required_text": [line for line in start.splitlines() if line.strip()],
                "reference_descriptions": [],
            },
            "end": {
                "prompt": end,
                "required_text": [line for line in end.splitlines() if line.strip()],
                "reference_descriptions": [],
            },
        },
        "промт_картинки": start,
        "промт_картинки_конец": end,
    }


async def _seed_frame(cards: list[dict[str, Any]], *, frame_number: int = 1) -> None:
    async with session_scope() as session:
        project = Project(id=_PROJECT_ID, slug="shot-ai-change", topic="t", hero_mode="auto")
        frame = Frame(
            project_id=_PROJECT_ID,
            number=frame_number,
            uuid="1414frame0000000000000001",
            voiceover_text="закадр всего кадра",
            attrs={"кадры": cards},
        )
        session.add_all([project, frame])


async def _read_cards(frame_number: int = 1) -> dict[str, dict[str, Any]]:
    async with session_scope() as session:
        frame = (
            await session.execute(
                select(Frame).where(
                    Frame.project_id == _PROJECT_ID,
                    Frame.number == frame_number,
                )
            )
        ).scalar_one()
        return {str(c.get("id")): c for c in (frame.attrs or {}).get("кадры") or []}


def _two_cards() -> list[dict[str, Any]]:
    return [
        _card(
            "S1-K1",
            start="OLD K1 START",
            end="OLD K1 END",
            action="K1: рука поправляет воротник",
            vo="закадр K1",
        ),
        _card(
            "S1-K2",
            start="OLD K2 START",
            end="OLD K2 END",
            action="K2: рука выводит строки заявления",
            vo="закадр K2",
        ),
    ]


@pytest.mark.asyncio
async def test_run_op_shot_ai_change_start_rewrites_and_regens_selected_shot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_frame(_two_cards())

    db_cards: list[dict[str, Any]] = []
    rewrite_kwargs: list[dict[str, Any]] = []
    seen_in_regen: dict[str, Any] = {}
    regen_calls: list[tuple[int, str]] = []

    async def fake_rewrite(**kwargs: Any) -> str:
        rewrite_kwargs.append(kwargs)
        db_cards.append(
            json.loads(Path(kwargs["db_card_path"]).read_text(encoding="utf-8"))
        )
        return "NEW K2 START"

    monkeypatch.setattr(
        "app.services.montage_board_apply.rewrite_prompt_via_gpt",
        fake_rewrite,
    )

    async def fake_regen(session_: Any, project_: Any, *, frame_number: int, shot_id: str):
        regen_calls.append((frame_number, shot_id))
        # Свежая сессия после сохранения промта: реген обязан видеть новый текст.
        frame = (
            await session_.execute(
                select(Frame).where(
                    Frame.project_id == _PROJECT_ID,
                    Frame.number == frame_number,
                )
            )
        ).scalar_one()
        cards = {str(c.get("id")): c for c in (frame.attrs or {}).get("кадры") or []}
        seen_in_regen.update(
            {
                "k2_start": cards["S1-K2"]["image_prompt"]["start"]["prompt"],
                "k2_end": cards["S1-K2"]["image_prompt"]["end"]["prompt"],
                "k2_legacy": cards["S1-K2"]["промт_картинки"],
                "k1_start": cards["S1-K1"]["image_prompt"]["start"]["prompt"],
            }
        )
        return "S1-K2", Path("/tmp") / f"{shot_id}.png"

    monkeypatch.setattr(
        "app.services.plan_cinema.shots_render.regenerate_shot_image",
        fake_regen,
    )

    op = {
        "type": "image_ai_change_shot",
        "frame_number": 1,
        "shot": 1,
        "shot_id": "S1-K2",
        "reasoning": True,
        "instruction": "руки крупнее, холодный свет",
    }
    result = await _run_op_with_short_sessions(_PROJECT_ID, op, board={})

    # GPT получил карточку ровно выбранного шота, инструкцию и reasoning=True.
    kwargs = rewrite_kwargs[0]
    assert kwargs["reasoning"] is True
    assert kwargs["kind"] == "image"
    assert kwargs["rewrite_mode"] == "ai_change"
    assert kwargs["suppress_batch"] is True
    assert kwargs["instruction"] == "руки крупнее, холодный свет"
    assert kwargs["action"] == "K2: рука выводит строки заявления"
    assert kwargs["voiceover_text"].strip() == "закадр K2"
    row = db_cards[0]["frames"][0]
    assert [str(c.get("id")) for c in row["кадры"]] == ["S1-K2"]
    assert "K1" not in json.dumps(row["кадры"], ensure_ascii=False)
    assert row["shot01_action"] == "K2: рука выводит строки заявления"
    assert row["действие"] == "K2: рука выводит строки заявления"
    assert "закадр всего кадра" != row["voiceover_text"]
    assert "закадр K2" in row["voiceover_text"]

    # Промт записан в START выбранного шота, END и соседний K1 не тронуты.
    assert regen_calls == [(1, "S1-K2")]
    assert seen_in_regen == {
        "k2_start": "NEW K2 START",
        "k2_end": "OLD K2 END",
        "k2_legacy": "NEW K2 START",
        "k1_start": "OLD K1 START",
    }
    cards = await _read_cards()
    assert cards["S1-K2"]["image_prompt"]["start"]["prompt"] == "NEW K2 START"
    assert cards["S1-K2"]["image_prompt"]["end"]["prompt"] == "OLD K2 END"
    assert cards["S1-K2"]["промт_картинки"] == "NEW K2 START"
    assert cards["S1-K1"]["image_prompt"]["start"]["prompt"] == "OLD K1 START"

    # Результат без path: фронт перечитает доску и покажет промт + новый PNG.
    assert result["ok"] is True
    assert result["shot_id"] == "S1-K2"
    assert result["shot"] == 1
    assert result["highlight"] == "1:shot:S1-K2"
    assert "path" not in result


@pytest.mark.asyncio
async def test_run_op_shot_ai_change_end_uses_chosen_card_voiceover_and_end_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_frame(_two_cards())

    rewrite = AsyncMock(return_value="NEW K2 END")
    monkeypatch.setattr(
        "app.services.montage_board_apply.rewrite_prompt_via_gpt",
        rewrite,
    )
    regen_calls: list[tuple[int, str]] = []

    async def fake_regen(session_: Any, project_: Any, *, frame_number: int, shot_id: str):
        regen_calls.append((frame_number, shot_id))
        return "S1-K2-END", Path("/tmp") / f"{shot_id}.png"

    monkeypatch.setattr(
        "app.services.plan_cinema.shots_render.regenerate_shot_image",
        fake_regen,
    )

    op = {
        "type": "image_ai_change_shot",
        "frame_number": 1,
        "shot": 2,
        "shot_id": "S1-K2-END",
        "reasoning": True,
    }
    result = await _run_op_with_short_sessions(_PROJECT_ID, op, board={})

    kwargs = rewrite.await_args.kwargs
    assert kwargs["reasoning"] is True
    assert kwargs["kind"] == "image"
    assert kwargs["rewrite_mode"] == "ai_change"
    assert kwargs["instruction"] == ""
    assert kwargs["action"] == "K2: рука выводит строки заявления"
    assert kwargs["voiceover_text"].strip() == "закадр K2"

    db_row = json.loads(Path(kwargs["db_card_path"]).read_text(encoding="utf-8"))["frames"][0]
    assert [str(c.get("id")) for c in db_row["кадры"]] == ["S1-K2"]
    assert db_row["shot02_action"] == "K2: рука выводит строки заявления"

    assert regen_calls == [(1, "S1-K2-END")]
    cards = await _read_cards()
    assert cards["S1-K2"]["image_prompt"]["end"]["prompt"] == "NEW K2 END"
    assert cards["S1-K2"]["промт_картинки_конец"] == "NEW K2 END"
    assert cards["S1-K2"]["image_prompt"]["start"]["prompt"] == "OLD K2 START"
    assert cards["S1-K2"]["промт_картинки"] == "OLD K2 START"
    assert cards["S1-K1"]["image_prompt"]["end"]["prompt"] == "OLD K1 END"

    assert result["ok"] is True
    assert result["shot_id"] == "S1-K2-END"
    assert result["shot"] == 2
    assert result["highlight"] == "1:shot:S1-K2-END"
    assert "path" not in result


@pytest.mark.asyncio
async def test_run_op_shot_ai_change_saves_prompt_before_failed_regen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Промт коммитится до платного регена: его падение не откатывает текст."""
    await _seed_frame(_two_cards())
    monkeypatch.setattr(
        "app.services.montage_board_apply.rewrite_prompt_via_gpt",
        AsyncMock(return_value="NEW K1 START"),
    )

    async def broken_regen(session_: Any, project_: Any, *, frame_number: int, shot_id: str):
        raise RuntimeError("провайдер упал")

    monkeypatch.setattr(
        "app.services.plan_cinema.shots_render.regenerate_shot_image",
        broken_regen,
    )

    with pytest.raises(RuntimeError, match="провайдер упал"):
        await _run_op_with_short_sessions(
            _PROJECT_ID,
            {
                "type": "image_ai_change_shot",
                "frame_number": 1,
                "shot": 1,
                "shot_id": "S1-K1",
                "reasoning": True,
            },
            board={},
        )

    cards = await _read_cards()
    assert cards["S1-K1"]["image_prompt"]["start"]["prompt"] == "NEW K1 START"
    assert cards["S1-K1"]["промт_картинки"] == "NEW K1 START"
    assert cards["S1-K2"]["image_prompt"]["start"]["prompt"] == "OLD K2 START"


@pytest.mark.asyncio
async def test_run_op_shot_ai_change_rejects_missing_shot_without_gpt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_frame(_two_cards())
    rewrite = AsyncMock(return_value="SHOULD NOT BE CALLED")
    regen = AsyncMock()
    monkeypatch.setattr("app.services.montage_board_apply.rewrite_prompt_via_gpt", rewrite)
    monkeypatch.setattr(
        "app.services.plan_cinema.shots_render.regenerate_shot_image",
        regen,
    )

    with pytest.raises(RuntimeError, match="S1-K9"):
        await _run_op_with_short_sessions(
            _PROJECT_ID,
            {
                "type": "image_ai_change_shot",
                "frame_number": 1,
                "shot": 1,
                "shot_id": "S1-K9",
                "reasoning": True,
            },
            board={},
        )
    assert rewrite.await_count == 0
    assert regen.await_count == 0


def test_shot_ai_change_in_image_phase_and_queue_normalize() -> None:
    assert "image_ai_change_shot" in _IMAGE_OP_TYPES
    op = {
        "type": "image_ai_change_shot",
        "frame_number": 3,
        "shot": 2,
        "shot_id": "S1-K2-END",
        "reasoning": True,
        "instruction": "холодный свет",
    }
    assert slot_key_from_op(op) == "3:shot:S1-K2-END"
    # Старое поведение image_regen_shot не меняем.
    assert (
        slot_key_from_op(
            {"type": "image_regen_shot", "frame_number": 3, "shot": 2, "shot_id": "S1-K2"}
        )
        == "3:image2"
    )
    cleaned = normalize_queue_ops([op])
    assert cleaned == [op]
    ordered = order_montage_pending_ops(
        [
            {"type": "video_regen", "frame_number": 1, "shot": 1},
            op,
        ]
    )
    assert ordered[0]["type"] == "image_ai_change_shot"
