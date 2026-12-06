"""Production preparation of stills directly from Shots and an existing full location.

No background-planning/rendering step, no invented camera, no provider calls.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any


def location_reference(project: Any, attrs: dict, backgrounds: dict) -> dict:
    from app.services.plan_cinema.background_reference import reference_info

    passport = attrs.get("паспорт_локации") or {}
    location_id = passport.get("id")
    if not location_id:
        raise ValueError("Шоты: отсутствует паспорт исходной локации")
    code = str(attrs.get("фон") or "")
    source = backgrounds.get(code)
    if not isinstance(source, dict) or source.get("location_id") != location_id:
        matches = [(key, value) for key, value in backgrounds.items()
                   if value.get("location_id") == location_id and not value.get("archived")]
        if len(matches) != 1:
            raise ValueError("Нужен единственный исходный референс локации, не план Фонов")
        code, source = matches[0]
    value = reference_info(project, {**source, "id": code, "location_code": code})
    if not value.get("ready"):
        raise ValueError("Исходный референс локации не готов или устарел")
    return {**{key: str(item) if isinstance(item, Path) else item for key, item in value.items()},
            "code": str(value.get("location_code") or code), "location_id": location_id}


def compile_cards(project: Any, frame: Any, characters: dict, backgrounds: dict,
                  template: str, shot_ids: list[str] | None = None, *, metadata_only: bool = False) -> tuple[list[dict], list[dict]]:
    from app.services.plan_cinema.direct_shot_prompts import build_card

    attrs = frame.attrs or {}
    cards = copy.deepcopy(attrs.get("кадры") or [])
    selected = set(shot_ids) if shot_ids is not None else {card.get("id") for card in cards}
    if not selected or any(sum(card.get("id") == sid for card in cards) != 1 for sid in selected):
        raise ValueError("Выбранные шоты отсутствуют или неоднозначны")
    location = location_reference(project, attrs, backgrounds)
    compiled = []
    for index, card in enumerate(cards):
        if card.get("id") not in selected:
            continue
        value = build_card(card, attrs, characters, location, template, metadata_only=metadata_only)
        contract = value.get("image_prompt_v2") or {}
        if contract.get("status") != "ready":
            raise ValueError(f"{card.get('id')}: " + "; ".join(contract.get("reasons") or []))
        cards[index] = value
        compiled.append(value)
    return cards, compiled


def direct_frames(frames: list[Any]) -> bool:
    cards = [card for frame in frames for card in (frame.attrs or {}).get("кадры", [])
             if isinstance(card, dict) and card.get("активен") is not False]
    return bool(cards) and all(isinstance(card.get("съемка"), dict) for card in cards)


async def prepare_frames(session: Any, project: Any, frames: list[Any], *, template: str | None = None) -> int:
    """Compile all inputs before publishing any frame. No image or text model calls."""
    from app.services.plan_cinema import apply
    from app.services.plan_cinema.nodes import _BY_KIND, _read_master

    template = template or _read_master(project, "n_excel_gpt_pk_prompts_v2", _BY_KIND["prompts_v2"])
    characters = await apply.load_characters(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    prepared = [(frame, compile_cards(project, frame, characters, backgrounds, template)[0]) for frame in frames]
    for frame, cards in prepared:
        await apply.write_scene_attrs(session, project, str(frame.uuid), {"кадры": cards})
        frame.attrs = {**(frame.attrs or {}), "кадры": cards}
    await session.commit()
    return sum(len(cards) for _, cards in prepared)


async def prepare_shot(session: Any, project: Any, frame: Any, shot_id: str) -> dict:
    """Compile and publish exactly one requested card without altering raw Shots."""
    from app.services.plan_cinema import apply
    from app.services.plan_cinema.nodes import _BY_KIND, _read_master

    template = _read_master(project, "n_excel_gpt_pk_prompts_v2", _BY_KIND["prompts_v2"])
    characters = await apply.load_characters(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    cards, compiled = compile_cards(project, frame, characters, backgrounds, template, [shot_id])
    await apply.write_scene_attrs(session, project, str(frame.uuid), {"кадры": cards})
    await session.commit()
    return compiled[0]
