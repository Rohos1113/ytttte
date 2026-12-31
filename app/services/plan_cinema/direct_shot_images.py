"""Production preparation of stills directly from Shots and an existing full location.

No background-planning/rendering step, no invented camera, no provider calls.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any


def _child_code(code: str) -> bool:
    return "__" in code


def location_reference(project: Any, attrs: dict, backgrounds: dict,
                       card: Any = None, *, allow_unready: bool = False) -> dict:
    """Pick the exact background reference for a shot: its фон_код or legacy scene фон.

    ``card`` is the shot owning ``фон_код`` (main or child background). Legacy
    callers without a card keep the old scene-level behavior, so old projects
    and existing mocks stay valid.
    """
    from app.services.plan_cinema.background_reference import reference_info

    passport = attrs.get("паспорт_локации") or {}
    location_id = passport.get("id")
    if not location_id:
        raise ValueError("Шоты: отсутствует паспорт исходной локации")
    requested = str((card or {}).get("фон_код") or "").strip() if isinstance(card, dict) else ""
    scene_code = str(attrs.get("фон") or "").strip()
    code = requested or scene_code
    if not code and location_id in backgrounds:
        code = str(location_id)
    source_key = code
    source = backgrounds.get(code) if code else None
    if source is None and code:
        # Новая Логика задаёт корневой фон_код как location_id (``temple_square``),
        # а карточки локаций лежат в реестре под ключом ``loc_…``. Ищем
        # единственную корневую карточку этой локации; дочерние не подменяем.
        root_matches = [
            (key, value) for key, value in backgrounds.items()
            if isinstance(value, dict)
            and not value.get("_location_child")
            and str(value.get("location_id") or "").strip() == code
        ]
        if len(root_matches) == 1:
            source_key, source = root_matches[0]
    if isinstance(source, dict):
        owner = str(source.get("location_id") or "").strip()
        # Дочерний фон принадлежит той же физической локации (location_id корня).
        if owner and owner != location_id:
            raise ValueError(
                f"Шот: фон {code!r} относится к другой локации ({owner!r}), "
                f"а паспорт сцены — {location_id!r}"
            )
    else:
        # Явно указанный фон (в т.ч. дочерний) без карточки в слое локаций —
        # ошибка: подменять его родителем нельзя.
        if requested and (requested != scene_code or _child_code(requested)):
            raise ValueError(
                f"Шот {((card or {}).get('id') if isinstance(card, dict) else '') or ''}: "
                f"фон {requested!r} не найден в локациях; нужен референс этого фона"
            )
        matches = [(key, value) for key, value in backgrounds.items()
                   if isinstance(value, dict) and value.get("location_id") == location_id
                   and not value.get("archived") and not value.get("_location_child")]
        if len(matches) != 1:
            raise ValueError("Нужен единственный исходный референс локации, не план Фонов")
        source_key, source = matches[0]
    value = reference_info(project, {**source, "id": source_key, "location_code": source_key})
    if not value.get("ready"):
        if not allow_unready:
            raise ValueError("Исходный референс локации не готов или устарел")
        # Промт можно собрать и до рендера локации: текст опирается на паспорт,
        # а готовый референс прикладывается позже, на этапе генерации картинки.
        return {
            "id": code,
            "code": str(code),
            "location_code": str(code),
            "location_id": location_id,
            "ready": False,
            "passport_only": True,
            "key": "",
            "sha256": "",
            "prompt": "",
            "layout": None,
            "instruction": "",
            "view_orientations": {},
            "path": None,
            "manifest": None,
            # Для промта до рендера референса: описание зоны и имя из карточки.
            "description": str(source.get("описание") or source.get("что_видно") or ""),
            "name": str(source.get("место") or source.get("имя") or ""),
        }
    return {**{key: str(item) if isinstance(item, Path) else item for key, item in value.items()},
            "code": str(value.get("location_code") or code), "location_id": location_id}


def compile_cards(project: Any, frame: Any, characters: dict, backgrounds: dict,
                  template: str, shot_ids: list[str] | None = None, *, metadata_only: bool = False,
                  allow_unready_location: bool = False, allow_unproven_end: bool = False) -> tuple[list[dict], list[dict]]:
    from app.services.plan_cinema.direct_shot_prompts import build_card

    attrs = frame.attrs or {}
    cards = copy.deepcopy(attrs.get("кадры") or [])
    selected = set(shot_ids) if shot_ids is not None else {card.get("id") for card in cards}
    if not selected or any(sum(card.get("id") == sid for card in cards) != 1 for sid in selected):
        raise ValueError("Выбранные шоты отсутствуют или неоднозначны")
    scene_code = str(attrs.get("фон") or "").strip()
    pending = [card for card in cards if card.get("id") in selected]
    # Фон сцены нужен только для шотов без собственного фон_код (старые данные).
    # В новых данных у каждого шота свой код, а у корня и детей один location_id,
    # поэтому «единственный референс по location_id» тут неоднозначен и не нужен.
    needs_default = any(
        not str(card.get("фон_код") or "").strip()
        or str(card.get("фон_код") or "").strip() == scene_code
        for card in pending
    )
    default_location = (
        location_reference(project, attrs, backgrounds, allow_unready=allow_unready_location)
        if needs_default else None
    )
    locations: dict[str, dict] = {}
    compiled = []
    for index, card in enumerate(cards):
        if card.get("id") not in selected:
            continue
        # У каждого шота свой фон: основной или дочерний. Ссылка выбирается по
        # фон_код шота; старое поведение (один фон сцены) остаётся fallback.
        code = str(card.get("фон_код") or "").strip()
        if not code or code == scene_code:
            location = default_location
        else:
            location = locations.get(code)
            if location is None:
                location = location_reference(
                    project, attrs, backgrounds, card,
                    allow_unready=allow_unready_location,
                )
                locations[code] = location
        if location is None:
            raise ValueError(f"{card.get('id')}: не выбран референс локации для фона {code!r}")
        value = build_card(
            card, attrs, characters, location, template, metadata_only=metadata_only,
            allow_unready_location=allow_unready_location, allow_unproven_end=allow_unproven_end,
        )
        contract = value.get("image_prompt") or {}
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
    from app.services.plan_cinema.locations_render import load_locations
    from app.services.plan_cinema.nodes import _BY_KIND, _read_master

    template = template or _read_master(project, "n_excel_gpt_pk_prompts_v2", _BY_KIND["prompts_v2"])
    characters = await apply.load_characters(session, project)
    backgrounds = await load_locations(session, project)
    prepared = [(frame, compile_cards(project, frame, characters, backgrounds, template)[0]) for frame in frames]
    for frame, cards in prepared:
        await apply.write_scene_attrs(session, project, str(frame.uuid), {"кадры": cards})
        frame.attrs = {**(frame.attrs or {}), "кадры": cards}
    await session.commit()
    return sum(len(cards) for _, cards in prepared)


async def prepare_shot(session: Any, project: Any, frame: Any, shot_id: str) -> dict:
    """Compile and publish exactly one requested card without altering raw Shots."""
    from app.services.plan_cinema import apply
    from app.services.plan_cinema.locations_render import load_locations
    from app.services.plan_cinema.nodes import _BY_KIND, _read_master

    template = _read_master(project, "n_excel_gpt_pk_prompts_v2", _BY_KIND["prompts_v2"])
    characters = await apply.load_characters(session, project)
    backgrounds = await load_locations(session, project)
    cards, compiled = compile_cards(project, frame, characters, backgrounds, template, [shot_id])
    await apply.write_scene_attrs(session, project, str(frame.uuid), {"кадры": cards})
    await session.commit()
    return compiled[0]
