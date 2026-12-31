"""Точечный ремонт данных plan_cinema патчами.

Отличается от прежнего task-цикла: операции меняют только указанные поля,
не перегенерируют реестры, не архивируют существующие карточки и не
перезапускают профильные ноды. Манифест — JSON с патчами по проблемам.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models import Entity, Frame, Project
from app.services.plan_cinema import apply as apply_plan

SCHEMA = "plan_cinema_patch_manifest_v1"


class PatchError(RuntimeError):
    """Патч не может быть применён без нарушения инвариантов."""


@dataclass
class PatchReport:
    batch_id: str
    baseline: str
    project_id: int
    patches: list[dict[str, Any]]
    operations: int
    dry_run: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "plan_cinema_patch_report_v1",
            "batch_id": self.batch_id,
            "baseline": self.baseline,
            "project_id": self.project_id,
            "dry_run": self.dry_run,
            "operations": self.operations,
            "patches": self.patches,
        }


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _int_field(op: dict[str, Any], key: str) -> int:
    """Числовое поле операции; отсутствие или нечисловое значение — PatchError."""
    raw = op.get(key)
    if raw is None:
        raise PatchError(f"операция {op.get('op')!r}: не указано поле {key!r}")
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise PatchError(
            f"операция {op.get('op')!r}: поле {key!r} должно быть числом"
        ) from exc


def _frame_label(number: int) -> str:
    return f"сцена {int(number)}"


def _character_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Поля карточки персонажа → канонические RU/EN ключи attrs."""
    pairs = (
        ("внешность", "look"),
        ("одежда", "clothes"),
        ("характер", "char"),
        ("правила", "rules"),
        ("голос", "voice_prompt"),
        ("размер", "size"),
    )
    out: dict[str, Any] = {}
    for ru, en in pairs:
        value = fields.get(ru, fields.get(en))
        if value is None:
            continue
        text = _clean(value)
        out[ru] = text
        out[en] = text
    return out


async def _load_project(session: AsyncSession, project_id: int) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise PatchError(f"проект {project_id} не найден")
    return project


async def _character(session: AsyncSession, project: Project, code: str) -> Entity | None:
    return (
        await session.execute(
            select(Entity).where(
                Entity.project_id == project.id,
                Entity.type == "character",
                Entity.code == code,
            )
        )
    ).scalar_one_or_none()


async def _item(session: AsyncSession, project: Project, code: str) -> Entity | None:
    return (
        await session.execute(
            select(Entity).where(
                Entity.project_id == project.id,
                Entity.type == "prop",
                Entity.code == code,
            )
        )
    ).scalar_one_or_none()


async def _frame(session: AsyncSession, project: Project, number: int) -> Frame:
    frame = (
        await session.execute(
            select(Frame).where(
                Frame.project_id == project.id,
                Frame.number == int(number),
            )
        )
    ).scalar_one_or_none()
    if frame is None:
        raise PatchError(f"сцена {number} не найдена")
    return frame


def _item_descriptions(project: Project) -> list[str]:
    raw = project.item_descriptions
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise PatchError("item_descriptions не является JSON-списком") from exc
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()]
    return []


async def _op_character_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    code = _clean(op.get("code"))
    if not re.fullmatch(r"c\d+", code):
        raise PatchError(f"некорректный код персонажа: {code!r}")
    if await _character(session, project, code) is not None:
        raise PatchError(f"персонаж {code} уже существует — перезапись запрещена")
    raw = op.get("character") or {}
    if not isinstance(raw, dict):
        raise PatchError("character должен быть объектом")
    card = dict(raw)
    card["id"] = code
    card.setdefault("имя", _clean(raw.get("name")))
    if not _clean(card.get("имя")):
        raise PatchError(f"у персонажа {code} нет имени")
    await apply_plan.write_entities(session, project, characters=[card])
    await session.flush()
    return {"op": "character_add", "code": code, "name": card["имя"], "scenes": []}


async def _op_character_fields_set(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    code = _clean(op.get("code"))
    ent = await _character(session, project, code)
    if ent is None:
        raise PatchError(f"персонаж {code} не найден")
    fields = op.get("fields") or {}
    if not isinstance(fields, dict) or not fields:
        raise PatchError(f"персонаж {code}: пустые поля")
    updated = _character_fields(fields)
    attrs = copy.deepcopy(ent.attrs or {})
    attrs.update(updated)
    ent.attrs = attrs
    flag_modified(ent, "attrs")
    await session.flush()
    return {
        "op": "character_fields_set",
        "code": code,
        "name": ent.name,
        "fields": sorted(updated),
    }


async def _op_scene_character_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    code = _clean(op.get("code"))
    if await _character(session, project, code) is None:
        raise PatchError(f"сцена {number}: персонаж {code} не заведён")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    cast = list(attrs.get("персонажи") or [])
    added = code not in cast
    if added:
        cast.append(code)
        attrs["персонажи"] = cast
        frame.attrs = attrs
        flag_modified(frame, "attrs")
        await session.flush()
    return {"op": "scene_character_add", "scene": number, "code": code, "added": added}


async def _op_item_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    code = _clean(op.get("code"))
    if not re.fullmatch(r"p\d+", code):
        raise PatchError(f"некорректный код предмета: {code!r}")
    if await _item(session, project, code) is not None:
        raise PatchError(f"предмет {code} уже существует — перезапись запрещена")
    name = _clean(op.get("name"))
    description = _clean(op.get("description"))
    if not name or not description:
        raise PatchError(f"предмет {code}: нужны имя и описание")
    frames = [_clean(x) for x in (op.get("frames") or []) if _clean(x)]
    existing_codes = [
        _clean(row)
        for row in (
            await session.execute(
                select(Entity.code).where(
                    Entity.project_id == project.id, Entity.type == "prop"
                )
            )
        ).scalars()
    ]
    expected = f"p{len(existing_codes) + 1:02d}"
    if code != expected:
        raise PatchError(
            f"предмет {code} не следующий свободный код ({expected}); "
            "коды не перенумеровываются"
        )
    entity = Entity(
        project_id=project.id,
        type="prop",
        code=code,
        name=name,
        attrs={
            "description": description,
            "описание": description,
            "кадры": frames,
            "кадров": len(frames),
        },
        sort_key=float(len(existing_codes) + 1) * 10.0,
    )
    session.add(entity)
    descs = _item_descriptions(project)
    descs.append(f"{name} — {description}")
    # item_descriptions — JSON-колонка: хранить список, не строку JSON.
    project.item_descriptions = descs
    flag_modified(project, "item_descriptions")
    await session.flush()
    return {"op": "item_add", "code": code, "name": name, "frames": frames}


async def _op_scene_item_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    name = _clean(op.get("name"))
    if not name:
        raise PatchError(f"сцена {number}: пустое имя предмета")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    items = list(attrs.get("предметы") or [])
    added = name not in items
    if added:
        items.append(name)
        attrs["предметы"] = items
        frame.attrs = attrs
        flag_modified(frame, "attrs")
        await session.flush()
    return {"op": "scene_item_add", "scene": number, "name": name, "added": added}


async def _op_shot_appearance_set(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    """Задать appearance варианта базовому коду в шотах сцены.

    Меняется только ``пространство.initial[base].appearance``; остальные
    поля кадра не перегенерируются.
    """
    number = _int_field(op, "scene")
    frame = await _frame(session, project, number)
    ids = {str(x).strip() for x in (op.get("shot_ids") or []) if str(x).strip()}
    mappings = op.get("mappings") or []
    if not isinstance(mappings, list) or not mappings:
        raise PatchError(f"сцена {number}: пустые appearance-маппинги")
    attrs = copy.deepcopy(frame.attrs or {})
    shots = list(attrs.get("кадры") or [])
    touched: list[str] = []
    missing: list[str] = []
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        sid = str(shot.get("id") or "")
        if ids and sid not in ids:
            continue
        space = dict(shot.get("пространство") or {})
        initial = dict(space.get("initial") or {})
        for raw in mappings:
            base = _clean(raw.get("code") if isinstance(raw, dict) else "")
            appearance = _clean(raw.get("appearance") if isinstance(raw, dict) else "")
            if not base or not appearance:
                continue
            entry = dict(initial.get(base) or {})
            entry["appearance"] = appearance
            initial[base] = entry
        space["initial"] = initial
        shot["пространство"] = space
        touched.append(sid)
    if ids:
        missing = sorted(ids - set(touched))
        if missing:
            raise PatchError(f"сцена {number}: шоты не найдены: {missing}")
    attrs["кадры"] = shots
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "shot_appearance_set",
        "scene": number,
        "shots": len(touched),
        "mappings": len(mappings),
    }


async def _op_shot_appearance_change_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    sid = _clean(op.get("shot_id"))
    entity = _clean(op.get("entity"))
    before = _clean(op.get("from"))
    after = _clean(op.get("to"))
    action = _clean(op.get("action"))
    if not all((sid, entity, before, after)):
        raise PatchError(f"сцена {number}: неполное appearance-изменение")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    found = False
    for shot in list(attrs.get("кадры") or []):
        if not isinstance(shot, dict) or str(shot.get("id") or "") != sid:
            continue
        found = True
        space = dict(shot.get("пространство") or {})
        changes = list(space.get("changes") or [])
        if not any(
            isinstance(c, dict)
            and str(c.get("entity") or "") == entity
            and str(c.get("field") or "") == "appearance"
            and str(c.get("from") or "") == before
            and str(c.get("to") or "") == after
            for c in changes
        ):
            changes.append(
                {
                    "entity": entity,
                    "field": "appearance",
                    "from": before,
                    "to": after,
                    "action": action,
                }
            )
        space["changes"] = changes
        shot["пространство"] = space
    if not found:
        raise PatchError(f"сцена {number}: шот {sid} не найден")
    attrs["кадры"] = list(attrs.get("кадры") or [])
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "shot_appearance_change_add",
        "scene": number,
        "shot_id": sid,
        "entity": entity,
        "from": before,
        "to": after,
    }


def _logic_unit(attrs: dict[str, Any], order: int) -> dict[str, Any]:
    logic = attrs.get("логика_сцены") or {}
    for scene in logic.get("сцены") or []:
        if not isinstance(scene, dict):
            continue
        for unit in scene.get("единицы") or []:
            if isinstance(unit, dict) and int(unit.get("порядок") or 0) == int(order):
                return unit
    raise PatchError(f"звено логики {order} не найдено")


async def _op_logic_unit_text_edit(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    order = _int_field(op, "order")
    field = _clean(op.get("field")) or "что_делает"
    mode = _clean(op.get("mode")) or "append"
    text = _clean(op.get("text"))
    old = _clean(op.get("old"))
    if not text and mode != "replace":
        raise PatchError(f"сцена {number}: пустая правка логики")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    unit = _logic_unit(attrs, order)
    current = _clean(unit.get(field))
    if mode == "replace":
        if not old:
            raise PatchError(f"сцена {number}, звено {order}: пустой фрагмент замены")
        if old not in current:
            if text and text in current:
                updated = current
            else:
                raise PatchError(
                    f"сцена {number}, звено {order}: фрагмент для замены не найден"
                )
        else:
            updated = current.replace(old, text, 1)
    elif mode == "prepend":
        if text and text in current:
            updated = current
        else:
            updated = f"{text}\n{current}" if current else text
    else:
        if text and text in current:
            updated = current
        else:
            updated = f"{current}\n{text}" if current else text
    unit[field] = updated
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "logic_unit_text_edit",
        "scene": number,
        "order": order,
        "field": field,
        "mode": mode,
        "chars": len(updated),
    }


async def _op_logic_unit_fields_set(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    order = _int_field(op, "order")
    fields = op.get("fields") or {}
    if not isinstance(fields, dict) or not fields:
        raise PatchError(f"сцена {number}: пустые поля звена")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    unit = _logic_unit(attrs, order)
    for key, value in fields.items():
        unit[str(key)] = value
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "logic_unit_fields_set",
        "scene": number,
        "order": order,
        "fields": sorted(fields),
    }


async def _op_logic_unit_items_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    order = _int_field(op, "order")
    raw_items = op.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        raise PatchError(f"сцена {number}, звено {order}: пустой список предметов")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    unit = _logic_unit(attrs, order)
    items = list(unit.get("предметы") or [])
    have = {
        _clean(item.get("код"))
        for item in items
        if isinstance(item, dict) and _clean(item.get("код"))
    }
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        code = _clean(raw.get("код"))
        name = _clean(raw.get("название"))
        if not code or not name or code in have:
            continue
        items.append({"название": name, "код": code})
        have.add(code)
    unit["предметы"] = items
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "logic_unit_items_add",
        "scene": number,
        "order": order,
        "codes": sorted(have),
    }


async def _op_scene_speech_set(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    speech = op.get("speech")
    if not isinstance(speech, dict):
        raise PatchError(f"сцена {number}: речь должна быть объектом")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    attrs["речь"] = speech
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "scene_speech_set",
        "scene": number,
        "type": _clean(speech.get("тип")),
        "replies": len(speech.get("реплики") or []),
    }


def _space_cards(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        card
        for card in (attrs.get("пространственные_кадры") or [])
        if isinstance(card, dict)
    ]


def _space_target_cards(
    cards: list[dict[str, Any]], scene: int, orders: list[int] | None
) -> list[dict[str, Any]]:
    if not orders:
        return cards
    wanted = {int(x) for x in orders}
    return [
        c
        for c in cards
        if str(c.get("id") or "") in {f"S{scene}-L{x}" for x in wanted}
    ]


async def _op_space_participant_code_set(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    names = {_clean(x) for x in (op.get("names") or []) if _clean(x)}
    code = _clean(op.get("code"))
    if not names or not code:
        raise PatchError(f"сцена {number}: нужны имена участников и код")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    hits = 0
    for card in _space_cards(attrs):
        for side in ("до", "после"):
            for participant in (card.get(side) or {}).get("персонажи") or []:
                if isinstance(participant, dict) and _clean(participant.get("имя")) in names:
                    participant["код"] = code
                    hits += 1
    if not hits:
        raise PatchError(
            f"сцена {number}: участники {sorted(names)} в карточках Пространства не найдены"
        )
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "space_participant_code_set",
        "scene": number,
        "names": sorted(names),
        "code": code,
        "hits": hits,
    }


async def _op_space_participant_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    orders = [int(x) for x in (op.get("orders") or [])]
    participant = op.get("participant") or {}
    if not isinstance(participant, dict) or not _clean(participant.get("код")):
        raise PatchError(f"сцена {number}: участник без кода")
    side = _clean(op.get("side")) or "both"
    if side not in ("до", "после", "both"):
        raise PatchError(f"сцена {number}: неизвестная сторона {side!r}")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    cards = _space_target_cards(_space_cards(attrs), number, orders)
    if not cards:
        raise PatchError(f"сцена {number}: карточки Пространства не найдены")
    added = 0
    for card in cards:
        for current_side in (("до", "после") if side == "both" else (side,)):
            section = card.get(current_side)
            if not isinstance(section, dict):
                section = {}
                card[current_side] = section
            people = list(section.get("персонажи") or [])
            code = _clean(participant.get("код"))
            if not any(isinstance(p, dict) and _clean(p.get("код")) == code for p in people):
                people.append(copy.deepcopy(participant))
                section["персонажи"] = people
                added += 1
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "space_participant_add",
        "scene": number,
        "orders": orders,
        "code": _clean(participant.get("код")),
        "added": added,
    }


async def _op_space_participant_fields_set(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    orders = [int(x) for x in (op.get("orders") or [])]
    side = _clean(op.get("side")) or "both"
    code = _clean(op.get("code"))
    fields = op.get("fields") or {}
    if not isinstance(fields, dict) or not fields:
        raise PatchError(f"сцена {number}: пустые поля участника")
    if not code:
        raise PatchError(f"сцена {number}: нужен код участника")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    cards = _space_target_cards(_space_cards(attrs), number, orders)
    touched = 0
    for card in cards:
        for current_side in ("до", "после") if side == "both" else (side,):
            section = card.get(current_side)
            if not isinstance(section, dict):
                section = {}
                card[current_side] = section
            people = list(section.get("персонажи") or [])
            found = False
            for person in people:
                if isinstance(person, dict) and _clean(person.get("код")) == code:
                    for key, value in fields.items():
                        person[str(key)] = value
                    found = True
                    touched += 1
            if not found:
                raise PatchError(
                    f"сцена {number}: участник {code} не найден в {card.get('id')} {current_side}"
                )
            section["персонажи"] = people
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "space_participant_fields_set",
        "scene": number,
        "orders": orders,
        "side": side,
        "code": code,
        "updated": touched,
    }


async def _op_space_item_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    orders = [int(x) for x in (op.get("orders") or [])]
    items = op.get("items") or []
    if not isinstance(items, list) or not items:
        raise PatchError(f"сцена {number}: нет предметов для Пространства")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    cards = _space_target_cards(_space_cards(attrs), number, orders)
    if not cards:
        raise PatchError(f"сцена {number}: карточки Пространства не найдены")
    added = 0
    for card in cards:
        for side in ("до", "после"):
            section = card.get(side)
            if not isinstance(section, dict):
                section = {}
                card[side] = section
            current = list(section.get("предметы") or [])
            for item in items:
                code = _clean(item.get("код"))
                if not code:
                    continue
                if not any(
                    isinstance(x, dict) and _clean(x.get("код")) == code for x in current
                ):
                    current.append(copy.deepcopy(item))
                    added += 1
            section["предметы"] = current
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "space_item_add",
        "scene": number,
        "orders": orders,
        "codes": sorted({_clean(x.get("код")) for x in items}),
        "added": added,
    }


async def _op_shot_text_append(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    ids = {_clean(x) for x in (op.get("shot_ids") or []) if _clean(x)}
    field = _clean(op.get("field")) or "действие"
    text = _clean(op.get("text"))
    if not ids or not text:
        raise PatchError(f"сцена {number}: нужны id шотов и текст")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    seen: set[str] = set()
    for shot in attrs.get("кадры") or []:
        if not isinstance(shot, dict):
            continue
        sid = _clean(shot.get("id"))
        if sid in ids:
            current = _clean(shot.get(field))
            if text not in current:
                shot[field] = f"{current}\n{text}" if current else text
            seen.add(sid)
    missing = sorted(ids - seen)
    if missing:
        raise PatchError(f"сцена {number}: шоты не найдены: {missing}")
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "shot_text_append",
        "scene": number,
        "shots": sorted(seen),
        "field": field,
    }


async def _op_shot_item_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    ids = {_clean(x) for x in (op.get("shot_ids") or []) if _clean(x)}
    codes = [_clean(x) for x in (op.get("codes") or []) if _clean(x)]
    if not codes:
        raise PatchError(f"сцена {number}: нужны коды предметов")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    seen: set[str] = set()
    for shot in attrs.get("кадры") or []:
        if not isinstance(shot, dict):
            continue
        sid = _clean(shot.get("id"))
        if not ids or sid in ids:
            items = list(shot.get("предметы") or [])
            for code in codes:
                if code not in items:
                    items.append(code)
            shot["предметы"] = items
            seen.add(sid)
    missing = sorted(ids - seen) if ids else []
    if missing:
        raise PatchError(f"сцена {number}: шоты не найдены: {missing}")
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "shot_item_add",
        "scene": number,
        "shots": sorted(seen),
        "codes": codes,
    }


async def _op_shot_fields_set(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    sid = _clean(op.get("shot_id"))
    fields = op.get("fields") or {}
    if not sid or not isinstance(fields, dict) or not fields:
        raise PatchError(f"сцена {number}: неполные поля шота")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    found = False
    for shot in attrs.get("кадры") or []:
        if isinstance(shot, dict) and _clean(shot.get("id")) == sid:
            found = True
            for key, value in fields.items():
                shot[str(key)] = value
    if not found:
        raise PatchError(f"сцена {number}: шот {sid} не найден")
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "shot_fields_set",
        "scene": number,
        "shot_id": sid,
        "fields": sorted(fields),
    }


async def _op_scene_text_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    addition = _clean(op.get("text"))
    if not addition:
        raise PatchError(f"сцена {number}: пустая текстовая правка")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    old = _clean(attrs.get("сцена"))
    position = _clean(op.get("position")) or "end"
    if addition in old:
        return {
            "op": "scene_text_add",
            "scene": number,
            "position": position,
            "chars_added": 0,
            "unchanged": True,
        }
    if position == "start":
        text = f"{addition}\n{old}" if old else addition
    else:
        text = f"{old}\n{addition}" if old else addition
    attrs["сцена"] = text
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "scene_text_add",
        "scene": number,
        "position": position,
        "chars_added": len(addition),
    }


async def _op_scene_text_replace(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    old = _clean(op.get("old"))
    new = _clean(op.get("new"))
    if not old:
        raise PatchError(f"сцена {number}: пустой фрагмент замены текста")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    current = _clean(attrs.get("сцена"))
    if old not in current:
        if new and new in current:
            return {"op": "scene_text_replace", "scene": number, "unchanged": True}
        raise PatchError(f"сцена {number}: фрагмент текста не найден")
    attrs["сцена"] = current.replace(old, new, 1)
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "scene_text_replace",
        "scene": number,
        "chars_added": len(attrs["сцена"]) - len(current),
    }


async def _op_scene_field_set(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    fields = op.get("fields") or {}
    if not isinstance(fields, dict) or not fields:
        raise PatchError(f"сцена {number}: пустые поля сцены")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    for key, value in fields.items():
        attrs[str(key)] = value
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "scene_field_set",
        "scene": number,
        "fields": sorted(fields),
    }


async def _op_item_frames_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    code = _clean(op.get("code"))
    ent = await _item(session, project, code)
    if ent is None:
        raise PatchError(f"предмет {code} не найден")
    attrs = copy.deepcopy(ent.attrs or {})
    frames = [_clean(x) for x in (attrs.get("кадры") or []) if _clean(x)]
    added: list[str] = []
    for item in op.get("frames") or []:
        label = _clean(item)
        if not label:
            continue
        if re.fullmatch(r"\d+", label):
            label = _frame_label(int(label))
        if label not in frames:
            frames.append(label)
            added.append(label)
    attrs["кадры"] = frames
    attrs["кадров"] = len(frames)
    ent.attrs = attrs
    flag_modified(ent, "attrs")
    await session.flush()
    return {"op": "item_frames_add", "code": code, "name": ent.name, "added": added}


async def _op_shot_text_replace(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    ids = {_clean(x) for x in (op.get("shot_ids") or []) if _clean(x)}
    field = _clean(op.get("field")) or "действие"
    old = _clean(op.get("old"))
    new = _clean(op.get("new"))
    if not old:
        raise PatchError(f"сцена {number}: пустой фрагмент замены шота")
    if not ids:
        raise PatchError(f"сцена {number}: нужны id шотов")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    seen: set[str] = set()
    for shot in attrs.get("кадры") or []:
        if not isinstance(shot, dict):
            continue
        sid = _clean(shot.get("id"))
        if sid not in ids:
            continue
        current = _clean(shot.get(field))
        if old not in current:
            if new and new in current:
                seen.add(sid)
                continue
            raise PatchError(f"сцена {number}, шот {sid}: фрагмент не найден")
        shot[field] = current.replace(old, new, 1)
        seen.add(sid)
    missing = sorted(ids - seen)
    if missing:
        raise PatchError(f"сцена {number}: шоты не найдены: {missing}")
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "shot_text_replace",
        "scene": number,
        "shots": sorted(seen),
        "field": field,
    }


async def _op_shot_camera_code_add(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    ids = {_clean(x) for x in (op.get("shot_ids") or []) if _clean(x)}
    code = _clean(op.get("code"))
    if not ids or not code:
        raise PatchError(f"сцена {number}: нужны id шотов и код камеры")
    part = _clean(op.get("part")) or "Фигура в пределах изображения."
    place = _clean(op.get("place")) or "В пределах изображения."
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    seen: set[str] = set()
    for shot in attrs.get("кадры") or []:
        if not isinstance(shot, dict):
            continue
        sid = _clean(shot.get("id"))
        if sid not in ids:
            continue
        seen.add(sid)
        camera = dict(shot.get("съемка") or {})
        for side in ("начало", "конец"):
            endpoint = camera.get(side)
            if not isinstance(endpoint, dict):
                continue
            rows = list(endpoint.get("видимые") or [])
            if any(
                isinstance(row, dict) and _clean(row.get("код")) == code
                for row in rows
            ):
                continue
            rows.append(
                {
                    "код": code,
                    "часть_тела": part,
                    "место_в_изображении": place,
                }
            )
            endpoint["видимые"] = rows
        shot["съемка"] = camera
    missing = sorted(ids - seen)
    if missing:
        raise PatchError(f"сцена {number}: шоты не найдены: {missing}")
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "shot_camera_code_add",
        "scene": number,
        "shots": sorted(seen),
        "code": code,
    }


async def _op_shot_drop_code(
    session: AsyncSession, project: Project, op: dict[str, Any]
) -> dict[str, Any]:
    number = _int_field(op, "scene")
    ids = {_clean(x) for x in (op.get("shot_ids") or []) if _clean(x)}
    codes = {_clean(x) for x in (op.get("codes") or []) if _clean(x)}
    if not codes:
        raise PatchError(f"сцена {number}: нужны коды для удаления")
    frame = await _frame(session, project, number)
    attrs = copy.deepcopy(frame.attrs or {})
    seen: set[str] = set()
    pattern = re.compile(r"\b(?:" + "|".join(re.escape(c) for c in codes) + r")\b")
    for shot in attrs.get("кадры") or []:
        if not isinstance(shot, dict):
            continue
        sid = _clean(shot.get("id"))
        if ids and sid not in ids:
            continue
        seen.add(sid)
        for field in ("кто_где", "позы"):
            current = str(shot.get(field) or "")
            if not current:
                continue
            paragraphs = current.split("\n")
            kept = [p for p in paragraphs if not pattern.search(p)]
            shot[field] = "\n".join(kept).strip()
        space = dict(shot.get("пространство") or {})
        initial = dict(space.get("initial") or {})
        for code in codes:
            initial.pop(code, None)
        space["initial"] = initial
        changes = [
            change
            for change in (space.get("changes") or [])
            if not (
                isinstance(change, dict)
                and _clean(change.get("entity")) in codes
            )
        ]
        if "changes" in space:
            space["changes"] = changes
        shot["пространство"] = space
        camera = shot.get("съемка")
        if isinstance(camera, dict):
            for side in ("начало", "конец"):
                endpoint = camera.get(side)
                if not isinstance(endpoint, dict):
                    continue
                endpoint["видимые"] = [
                    row
                    for row in (endpoint.get("видимые") or [])
                    if not (
                        isinstance(row, dict)
                        and _clean(row.get("код")) in codes
                    )
                ]
    if ids:
        missing = sorted(ids - seen)
        if missing:
            raise PatchError(f"сцена {number}: шоты не найдены: {missing}")
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    await session.flush()
    return {
        "op": "shot_drop_code",
        "scene": number,
        "codes": sorted(codes),
        "shots": sorted(seen),
    }


OPERATIONS = {
    "character_add": _op_character_add,
    "character_fields_set": _op_character_fields_set,
    "scene_character_add": _op_scene_character_add,
    "item_add": _op_item_add,
    "scene_item_add": _op_scene_item_add,
    "scene_text_add": _op_scene_text_add,
    "scene_text_replace": _op_scene_text_replace,
    "scene_field_set": _op_scene_field_set,
    "logic_unit_text_edit": _op_logic_unit_text_edit,
    "logic_unit_items_add": _op_logic_unit_items_add,
    "logic_unit_fields_set": _op_logic_unit_fields_set,
    "scene_speech_set": _op_scene_speech_set,
    "space_participant_code_set": _op_space_participant_code_set,
    "space_participant_add": _op_space_participant_add,
    "space_participant_fields_set": _op_space_participant_fields_set,
    "space_item_add": _op_space_item_add,
    "shot_text_append": _op_shot_text_append,
    "shot_text_replace": _op_shot_text_replace,
    "shot_camera_code_add": _op_shot_camera_code_add,
    "shot_drop_code": _op_shot_drop_code,
    "shot_item_add": _op_shot_item_add,
    "shot_fields_set": _op_shot_fields_set,
    "shot_appearance_set": _op_shot_appearance_set,
    "shot_appearance_change_add": _op_shot_appearance_change_add,
    "item_frames_add": _op_item_frames_add,
}


async def apply_manifest(
    session: AsyncSession,
    project: Project,
    manifest: dict[str, Any],
    *,
    dry_run: bool = False,
) -> PatchReport:
    if not isinstance(manifest, dict):
        raise PatchError("манифест должен быть объектом")
    if manifest.get("schema") != SCHEMA:
        raise PatchError(f"неизвестная схема манифеста: {manifest.get('schema')!r}")
    patches = manifest.get("patches") or []
    if not isinstance(patches, list) or not patches:
        raise PatchError("в манифесте нет патчей")
    report = PatchReport(
        batch_id=_clean(manifest.get("batch_id")) or "batch",
        baseline=_clean(manifest.get("baseline")),
        project_id=project.id,
        patches=[],
        operations=0,
        dry_run=dry_run,
    )
    seen_ids: set[str] = set()
    for patch in patches:
        if not isinstance(patch, dict):
            raise PatchError("патч должен быть объектом")
        patch_id = _clean(patch.get("id"))
        if not patch_id or patch_id in seen_ids:
            raise PatchError(f"пустой или повторный id патча: {patch_id!r}")
        seen_ids.add(patch_id)
        issue = _clean(patch.get("issue"))
        if not issue:
            raise PatchError(f"патч {patch_id}: не указана проблема")
        operations = patch.get("operations") or []
        if not isinstance(operations, list) or not operations:
            raise PatchError(f"патч {patch_id}: нет операций")
        applied: list[dict[str, Any]] = []
        for op in operations:
            if not isinstance(op, dict):
                raise PatchError(f"патч {patch_id}: операция должна быть объектом")
            name = _clean(op.get("op"))
            func = OPERATIONS.get(name)
            if func is None:
                raise PatchError(f"патч {patch_id}: неизвестная операция {name!r}")
            before_scene_casts: dict[int, list[str]] = {}
            before_scene_items: dict[int, list[str]] = {}
            if name == "scene_character_add":
                num = _int_field(op, "scene")
                fr = await _frame(session, project, num)
                before_scene_casts[num] = list((fr.attrs or {}).get("персонажи") or [])
            if name == "scene_item_add":
                num = _int_field(op, "scene")
                fr = await _frame(session, project, num)
                before_scene_items[num] = list((fr.attrs or {}).get("предметы") or [])
            result = await func(session, project, op)
            if before_scene_casts:
                result["before_cast"] = before_scene_casts
            if before_scene_items:
                result["before_items"] = before_scene_items
            applied.append(result)
            report.operations += 1
        report.patches.append(
            {
                "id": patch_id,
                "issue": issue,
                "source": _clean(patch.get("source")),
                "operations": applied,
            }
        )
    await session.flush()
    return report


async def verify_manifest(
    session: AsyncSession,
    project: Project,
    manifest: dict[str, Any],
) -> list[str]:
    """Проверить уже закоммиченные данные отдельной read-only-проверкой.

    Это не повтор operations: проверка читает текущую БД и сверяет
    фактическое поле с тем, что заявлено в манифесте. Нужна, чтобы CLI не
    печатал «применено» после молчаливого no-op (например, из-за того, что
    SQLAlchemy не заметил изменения вложенного JSON).
    """
    problems: list[str] = []
    frames: dict[int, dict[str, Any]] = {}
    entities: dict[tuple[str, str], Entity] = {}

    async def frame(number: int | None) -> dict[str, Any] | None:
        if number is None:
            raise PatchError("в операции не указан номер сцены")
        if number not in frames:
            row = await _frame(session, project, number)
            frames[number] = dict(row.attrs or {})
        return frames[number]

    async def entity(kind: str, code: str) -> Entity | None:
        key = (kind, code)
        if key not in entities:
            row = (
                await session.execute(
                    select(Entity).where(
                        Entity.project_id == project.id,
                        Entity.type == kind,
                        Entity.code == code,
                    )
                )
            ).scalar_one_or_none()
            if row is not None:
                entities[key] = row
        return entities.get(key)

    for patch in manifest.get("patches") or []:
        for op in patch.get("operations") or []:
            if not isinstance(op, dict):
                continue
            kind = _clean(op.get("op"))
            scene = _int_field(op, "scene") if op.get("scene") is not None else None
            if kind == "character_add":
                code = _clean(op.get("code"))
                ent = await entity("character", code)
                if ent is None:
                    problems.append(f"{patch.get('id')}: {code} не появился")
                    continue
                name = _clean((op.get("character") or {}).get("имя"))
                if name and ent.name != name:
                    problems.append(f"{patch.get('id')}: {code} имя {ent.name!r} != {name!r}")
                for key, value in _character_fields(op.get("character") or {}).items():
                    if dict(ent.attrs or {}).get(key) != value:
                        problems.append(
                            f"{patch.get('id')}: {code}.{key} не сохранено"
                        )
            elif kind == "character_fields_set":
                code = _clean(op.get("code"))
                ent = await entity("character", code)
                if ent is None:
                    problems.append(f"{patch.get('id')}: {code} не найден")
                    continue
                for key, value in _character_fields(op.get("fields") or {}).items():
                    if dict(ent.attrs or {}).get(key) != value:
                        problems.append(
                            f"{patch.get('id')}: {code}.{key} не сохранено"
                        )
            elif kind == "scene_character_add":
                data = await frame(scene)
                if data is None or _clean(op.get("code")) not in list(
                    data.get("персонажи") or []
                ):
                    problems.append(
                        f"{patch.get('id')}: сцена {scene} не содержит {op.get('code')}"
                    )
            elif kind == "scene_item_add":
                data = await frame(scene)
                if data is None or _clean(op.get("name")) not in list(
                    data.get("предметы") or []
                ):
                    problems.append(
                        f"{patch.get('id')}: сцена {scene} не содержит предмет {op.get('name')!r}"
                    )
            elif kind == "scene_text_add":
                data = await frame(scene)
                addition = _clean(op.get("text"))
                if data is None or addition not in _clean(data.get("сцена")):
                    problems.append(
                        f"{patch.get('id')}: сцена {scene} не содержит текст правки"
                    )
            elif kind == "item_add":
                code = _clean(op.get("code"))
                ent = await entity("prop", code)
                if ent is None:
                    problems.append(f"{patch.get('id')}: предмет {code} не появился")
                    continue
                if ent.name != _clean(op.get("name")):
                    problems.append(f"{patch.get('id')}: {code} имя не сохранено")
                desc = _clean(op.get("description"))
                if _clean(dict(ent.attrs or {}).get("описание")) != desc:
                    problems.append(f"{patch.get('id')}: {code} описание не сохранено")
                if desc and f"{_clean(op.get('name'))} — {desc}" not in _item_descriptions(project):
                    problems.append(
                        f"{patch.get('id')}: {code} отсутствует в item_descriptions"
                    )
            elif kind == "item_frames_add":
                code = _clean(op.get("code"))
                ent = await entity("prop", code)
                if ent is None:
                    problems.append(f"{patch.get('id')}: предмет {code} не найден")
                    continue
                have = {
                    _clean(x) for x in (dict(ent.attrs or {}).get("кадры") or [])
                }
                for raw in op.get("frames") or []:
                    label = _clean(raw)
                    if re.fullmatch(r"\d+", label):
                        label = _frame_label(int(label))
                    if label and label not in have:
                        problems.append(
                            f"{patch.get('id')}: {code} не содержит кадр {label!r}"
                        )
            elif kind == "shot_appearance_set":
                data = await frame(scene)
                if data is None:
                    problems.append(f"{patch.get('id')}: сцена {scene} не найдена")
                    continue
                ids = {
                    _clean(x) for x in (op.get("shot_ids") or []) if _clean(x)
                }
                mappings = [
                    (_clean(m.get("code")), _clean(m.get("appearance")))
                    for m in (op.get("mappings") or [])
                    if isinstance(m, dict)
                ]
                for shot in data.get("кадры") or []:
                    if not isinstance(shot, dict):
                        continue
                    if ids and _clean(shot.get("id")) not in ids:
                        continue
                    initial = (
                        (shot.get("пространство") or {}).get("initial") or {}
                    )
                    for base, appearance in mappings:
                        if not base or not appearance:
                            continue
                        got = (
                            (initial.get(base) or {}).get("appearance")
                            if isinstance(initial.get(base), dict)
                            else None
                        )
                        if str(got or "") != appearance:
                            problems.append(
                                f"{patch.get('id')}: {shot.get('id')} {base}→{appearance} не сохранено"
                            )
            elif kind == "shot_appearance_change_add":
                data = await frame(scene)
                if data is None:
                    problems.append(f"{patch.get('id')}: сцена {scene} не найдена")
                    continue
                sid = _clean(op.get("shot_id"))
                shot = next(
                    (
                        s
                        for s in (data.get("кадры") or [])
                        if isinstance(s, dict) and _clean(s.get("id")) == sid
                    ),
                    None,
                )
                if shot is None:
                    problems.append(f"{patch.get('id')}: {sid} не найден")
                    continue
                changes = (
                    (shot.get("пространство") or {}).get("changes") or []
                )
                found = any(
                    isinstance(c, dict)
                    and _clean(c.get("entity")) == _clean(op.get("entity"))
                    and _clean(c.get("field")) == "appearance"
                    and _clean(c.get("from")) == _clean(op.get("from"))
                    and _clean(c.get("to")) == _clean(op.get("to"))
                    for c in changes
                )
                if not found:
                    problems.append(
                        f"{patch.get('id')}: {sid} изменение {op.get('entity')} не сохранено"
                    )
            elif kind == "scene_text_replace":
                data = await frame(scene)
                new = _clean(op.get("new"))
                if data is None or (new and new not in _clean(data.get("сцена"))):
                    problems.append(
                        f"{patch.get('id')}: сцена {scene} не содержит новую редакцию"
                    )
            elif kind == "scene_field_set":
                data = await frame(scene)
                if data is None:
                    problems.append(f"{patch.get('id')}: сцена {scene} не найдена")
                    continue
                for key, value in (op.get("fields") or {}).items():
                    if data.get(str(key)) != value:
                        problems.append(
                            f"{patch.get('id')}: сцена {scene}.{key} не сохранено"
                        )
            elif kind == "logic_unit_items_add":
                data = await frame(scene)
                if data is None:
                    problems.append(f"{patch.get('id')}: сцена {scene} не найдена")
                    continue
                order = _int_field(op, "order")
                try:
                    unit = _logic_unit(data, order)
                except PatchError:
                    problems.append(
                        f"{patch.get('id')}: звено {order} логики не найдено"
                    )
                    continue
                have = {
                    _clean(item.get("код"))
                    for item in unit.get("предметы") or []
                    if isinstance(item, dict)
                }
                for raw in op.get("items") or []:
                    code = _clean(raw.get("код") if isinstance(raw, dict) else "")
                    if code and code not in have:
                        problems.append(
                            f"{patch.get('id')}: звено {order} не содержит предмет {code}"
                        )
            elif kind == "shot_text_replace":
                data = await frame(scene)
                if data is None:
                    problems.append(f"{patch.get('id')}: сцена {scene} не найдена")
                    continue
                ids = {
                    _clean(x) for x in (op.get("shot_ids") or []) if _clean(x)
                }
                field = _clean(op.get("field")) or "действие"
                new = _clean(op.get("new"))
                for shot in data.get("кадры") or []:
                    if not isinstance(shot, dict):
                        continue
                    if ids and _clean(shot.get("id")) not in ids:
                        continue
                    if new and new not in _clean(shot.get(field)):
                        problems.append(
                            f"{patch.get('id')}: {shot.get('id')}.{field} замена не сохранена"
                        )
            elif kind == "shot_camera_code_add":
                data = await frame(scene)
                if data is None:
                    problems.append(f"{patch.get('id')}: сцена {scene} не найдена")
                    continue
                ids = {
                    _clean(x) for x in (op.get("shot_ids") or []) if _clean(x)
                }
                code = _clean(op.get("code"))
                for shot in data.get("кадры") or []:
                    if not isinstance(shot, dict):
                        continue
                    if ids and _clean(shot.get("id")) not in ids:
                        continue
                    camera = shot.get("съемка") or {}
                    found = False
                    if isinstance(camera, dict):
                        for side in ("начало", "конец"):
                            endpoint = camera.get(side)
                            if not isinstance(endpoint, dict):
                                continue
                            if any(
                                isinstance(row, dict)
                                and _clean(row.get("код")) == code
                                for row in (endpoint.get("видимые") or [])
                            ):
                                found = True
                    if not found:
                        problems.append(
                            f"{patch.get('id')}: {shot.get('id')} камера не содержит {code}"
                        )
            elif kind == "shot_drop_code":
                data = await frame(scene)
                if data is None:
                    problems.append(f"{patch.get('id')}: сцена {scene} не найдена")
                    continue
                ids = {
                    _clean(x) for x in (op.get("shot_ids") or []) if _clean(x)
                }
                codes = {
                    _clean(x) for x in (op.get("codes") or []) if _clean(x)
                }
                pattern = re.compile(
                    r"\b(?:" + "|".join(re.escape(c) for c in codes) + r")\b"
                )
                for shot in data.get("кадры") or []:
                    if not isinstance(shot, dict):
                        continue
                    sid = _clean(shot.get("id"))
                    if ids and sid not in ids:
                        continue
                    blob = _clean(shot.get("кто_где")) + " " + _clean(shot.get("позы"))
                    if pattern.search(blob):
                        problems.append(
                            f"{patch.get('id')}: {sid} всё ещё содержит удалённый код"
                        )
                    initial = (shot.get("пространство") or {}).get("initial") or {}
                    if any(_clean(code) in initial for code in codes):
                        problems.append(
                            f"{patch.get('id')}: {sid} всё ещё содержит удалённый код в initial"
                        )
            elif kind in (
                "logic_unit_text_edit",
                "logic_unit_fields_set",
                "scene_speech_set",
                "space_participant_code_set",
                "space_participant_add",
                "space_participant_fields_set",
                "space_item_add",
                "shot_text_append",
                "shot_item_add",
                "shot_fields_set",
            ):
                if scene is None:
                    problems.append(
                        f"{patch.get('id')}: операция {kind} без номера сцены"
                    )
                    continue
                data = await frame(scene)
                if data is None:
                    problems.append(f"{patch.get('id')}: сцена {scene} не найдена")
                    continue
                if kind == "logic_unit_text_edit":
                    order = _int_field(op, "order")
                    field = _clean(op.get("field")) or "что_делает"
                    try:
                        unit = _logic_unit(data, order)
                    except PatchError:
                        problems.append(
                            f"{patch.get('id')}: звено {order} логики не найдено"
                        )
                        continue
                    current = _clean(unit.get(field))
                    if kind == "logic_unit_text_edit" and _clean(op.get("mode")) == "replace":
                        if _clean(op.get("text")) and _clean(op.get("text")) not in current:
                            problems.append(
                                f"{patch.get('id')}: звено {order}.{field} замена не сохранена"
                            )
                    elif _clean(op.get("text")) not in current:
                        problems.append(
                            f"{patch.get('id')}: звено {order}.{field} текст не сохранён"
                        )
                elif kind == "logic_unit_fields_set":
                    order = _int_field(op, "order")
                    try:
                        unit = _logic_unit(data, order)
                    except PatchError:
                        problems.append(
                            f"{patch.get('id')}: звено {order} логики не найдено"
                        )
                        continue
                    for key, value in (op.get("fields") or {}).items():
                        if unit.get(str(key)) != value:
                            problems.append(
                                f"{patch.get('id')}: звено {order}.{key} не сохранено"
                            )
                elif kind == "scene_speech_set":
                    if data.get("речь") != op.get("speech"):
                        problems.append(f"{patch.get('id')}: речь сцены не сохранена")
                elif kind == "space_participant_code_set":
                    names = {_clean(x) for x in (op.get("names") or []) if _clean(x)}
                    code = _clean(op.get("code"))
                    matched = False
                    for card in _space_cards(data):
                        for side in ("до", "после"):
                            for person in (card.get(side) or {}).get("персонажи") or []:
                                if (
                                    isinstance(person, dict)
                                    and _clean(person.get("имя")) in names
                                ):
                                    matched = True
                                    if _clean(person.get("код")) != code:
                                        problems.append(
                                            f"{patch.get('id')}: {person.get('имя')} не получил код {code}"
                                        )
                    if not matched:
                        problems.append(
                            f"{patch.get('id')}: участники {sorted(names)} не найдены"
                        )
                elif kind == "space_participant_add":
                    code = _clean((op.get("participant") or {}).get("код"))
                    orders = [int(x) for x in (op.get("orders") or [])]
                    side = _clean(op.get("side")) or "both"
                    cards = _space_target_cards(_space_cards(data), scene, orders)
                    for card in cards:
                        for current_side in (
                            ("до", "после") if side == "both" else (side,)
                        ):
                            people = (card.get(current_side) or {}).get("персонажи") or []
                            if not any(
                                isinstance(p, dict) and _clean(p.get("код")) == code
                                for p in people
                            ):
                                problems.append(
                                    f"{patch.get('id')}: {card.get('id')} {current_side} не содержит {code}"
                                )
                elif kind == "space_participant_fields_set":
                    code = _clean(op.get("code"))
                    orders = [int(x) for x in (op.get("orders") or [])]
                    side = _clean(op.get("side")) or "both"
                    cards = _space_target_cards(_space_cards(data), scene, orders)
                    for card in cards:
                        for current_side in (
                            ("до", "после") if side == "both" else (side,)
                        ):
                            people = (card.get(current_side) or {}).get("персонажи") or []
                            person = next(
                                (
                                    p
                                    for p in people
                                    if isinstance(p, dict) and _clean(p.get("код")) == code
                                ),
                                None,
                            )
                            if person is None:
                                problems.append(
                                    f"{patch.get('id')}: {card.get('id')} {current_side} не содержит участника {code}"
                                )
                                continue
                            for key, value in (op.get("fields") or {}).items():
                                if person.get(str(key)) != value:
                                    problems.append(
                                        f"{patch.get('id')}: {card.get('id')} {current_side} {code}.{key} не сохранено"
                                    )
                elif kind == "space_item_add":
                    orders = [int(x) for x in (op.get("orders") or [])]
                    cards = _space_target_cards(_space_cards(data), scene, orders)
                    codes = {
                        _clean(x.get("код")) for x in (op.get("items") or []) if isinstance(x, dict)
                    }
                    for card in cards:
                        for current_side in ("до", "после"):
                            items = (card.get(current_side) or {}).get("предметы") or []
                            have = {
                                _clean(x.get("код"))
                                for x in items
                                if isinstance(x, dict)
                            }
                            for code in codes:
                                if code and code not in have:
                                    problems.append(
                                        f"{patch.get('id')}: {card.get('id')} {current_side} не содержит {code}"
                                    )
                elif kind == "shot_text_append":
                    ids = {_clean(x) for x in (op.get("shot_ids") or []) if _clean(x)}
                    field = _clean(op.get("field")) or "действие"
                    text = _clean(op.get("text"))
                    for shot in data.get("кадры") or []:
                        if not isinstance(shot, dict):
                            continue
                        if ids and _clean(shot.get("id")) not in ids:
                            continue
                        if text and text not in _clean(shot.get(field)):
                            problems.append(
                                f"{patch.get('id')}: {shot.get('id')}.{field} текст не сохранён"
                            )
                elif kind == "shot_item_add":
                    ids = {_clean(x) for x in (op.get("shot_ids") or []) if _clean(x)}
                    item_codes = [
                        _clean(x) for x in (op.get("codes") or []) if _clean(x)
                    ]
                    for shot in data.get("кадры") or []:
                        if not isinstance(shot, dict):
                            continue
                        if ids and _clean(shot.get("id")) not in ids:
                            continue
                        items = shot.get("предметы") or []
                        for code in item_codes:
                            if code not in items:
                                problems.append(
                                    f"{patch.get('id')}: {shot.get('id')} не содержит предмет {code}"
                                )
                elif kind == "shot_fields_set":
                    sid = _clean(op.get("shot_id"))
                    shot = next(
                        (
                            s
                            for s in (data.get("кадры") or [])
                            if isinstance(s, dict) and _clean(s.get("id")) == sid
                        ),
                        None,
                    )
                    if shot is None:
                        problems.append(f"{patch.get('id')}: {sid} не найден")
                        continue
                    for key, value in (op.get("fields") or {}).items():
                        if shot.get(str(key)) != value:
                            problems.append(
                                f"{patch.get('id')}: {sid}.{key} не сохранено"
                            )
    return problems
