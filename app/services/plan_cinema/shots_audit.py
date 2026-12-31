"""Финальная проверка Шотов после ноды «Шоты».

Нода кодовая: находит расхождения между карточками Пространства и кадрами,
мягко исправляет/дополняет данные в БД и собирает HTML-отчёт. Она не роняет
конвейер из-за мелких несостыковок: проблемные места попадают в отчёт и в
``unresolved``, а всё, что можно безопасно починить, чинится.

Правила состояния — из промта Шотов:
* ``пространство.changes`` текущего шота описывает разницу между предыдущим и
  текущим стартами, то есть результат предыдущего действия;
* надетый предмет (рубище, плащ, шлем) становится вариантом внешности
  персонажа и не дублируется отдельным кодом в ``предметы``;
* пара «старт/конец» нужна для читаемой смены состояния, а не только для входа;
* статика камеры не должна быть режимом по умолчанию.
"""

from __future__ import annotations

import copy
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

_STRONG_ACTION_WORDS = (
    "надевает", "надевает", "снимает", "открывает", "закрывает", "раскрывает",
    "захлопывает", "откидывает", "берёт", "берет", "кладёт", "кладет",
    "передаёт", "передает", "протягивает", "вкладывает", "извлекает", "вынимает",
    "вонзает", "пронзает", "ударяет", "вырывает", "бросает", "роняет", "встаёт",
    "встает", "садится", "ложится", "падает", "выходит", "входит", "выбегает",
    "вбегает", "проходит", "идёт", "идет", "бежит", "поднимается", "спускается",
    "приземляется", "взлетает", "взлетают", "летит", "летят", "поворачивается",
    "разворачивается", "наклоняется", "выпрямляется", "поднимает", "опускает",
    "забирает", "отпускает", "сжимает", "разжимает", "облачается", "одевает",
    "срывает", "натягивает", "выбирается", "выносит", "вносит", "выводит",
    "вводит", "отходит", "подходит", "отступает", "наступает", "шагает",
)
_STATIC_WORDS = (
    "фиксация результата", "не повторяет", "без нового движения", "нового движения нет",
    "не меняется", "не меняя",
)
_ITEM_FIELD_MAP = {"где": "zone", "состояние": "pose", "виден": "visible"}
_CHAR_FIELD_MAP = {
    "где": "zone", "поза": "pose", "взгляд": "facing", "держит": "holding", "виден": "visible",
}


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _item_map(section: Any) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("код")): item
        for item in ((section or {}).get("предметы") or [])
        if isinstance(item, Mapping) and item.get("код")
    }


def _char_map(section: Any) -> dict[str, dict[str, Any]]:
    return {
        str(person.get("код")): person
        for person in ((section or {}).get("персонажи") or [])
        if isinstance(person, Mapping) and person.get("код")
    }


def _cards_by_order(cards: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for card in cards or []:
        order = card.get("логика_порядок")
        if isinstance(order, int):
            out[order] = card
    return out


def _first_card(shot: Mapping[str, Any], cards: Mapping[int, Mapping[str, Any]]) -> Mapping[str, Any] | None:
    ids = [int(x) for x in (shot.get("логика_ids") or []) if isinstance(x, int)]
    for order in sorted(ids):
        if order in cards:
            return cards[order]
    return None


def _is_fixation(shot: Mapping[str, Any]) -> bool:
    action = _text(shot.get("действие")).lower()
    return action.startswith("фиксация результата") or any(word in action for word in _STATIC_WORDS)


def _is_worn(item: Mapping[str, Any]) -> bool:
    state = _text(item.get("состояние")).lower()
    where = _text(item.get("где")).lower()
    if "не надет" in state or "ещё не" in state or "еще не" in state:
        return False
    return any(
        token in state
        for token in ("надето", "надет", "на теле", "на плечах", "облачен", "облачён")
    ) or ("на теле" in where and "руби" in state)


def _door_state(item: Mapping[str, Any]) -> str | None:
    text = _text(item.get("состояние")).lower()
    if not text:
        return None
    if "закрыт" in text and ("створк" in text or "люк" in text or "двер" in text):
        return "closed"
    if ("открыт" in text or "раскрыт" in text) and ("створк" in text or "люк" in text or "двер" in text):
        return "open"
    return None


def _item_signature(item: Mapping[str, Any]) -> tuple[str, str, str, Any]:
    return (
        _text(item.get("где")),
        _text(item.get("состояние")),
        _text(item.get("у_кого")),
        bool(item.get("виден")),
    )


def _item_fields(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[tuple[str, Any, Any]]:
    out: list[tuple[str, Any, Any]] = []
    for raw, field in _ITEM_FIELD_MAP.items():
        old, new = before.get(raw), after.get(raw)
        if raw == "виден":
            if bool(old) != bool(new):
                out.append((field, bool(old), bool(new)))
        elif _text(old) != _text(new) and _text(old) and _text(new):
            out.append((field, _text(old), _text(new)))
    old_door, new_door = _door_state(before), _door_state(after)
    if old_door and new_door and old_door != new_door:
        out.append(("door", old_door, new_door))
    return out


def _char_fields(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[tuple[str, Any, Any]]:
    out: list[tuple[str, Any, Any]] = []
    for raw, field in _CHAR_FIELD_MAP.items():
        old, new = before.get(raw), after.get(raw)
        if raw == "держит":
            old_list = [str(x) for x in (old or [])]
            new_list = [str(x) for x in (new or [])]
            if old_list != new_list:
                out.append((field, old_list, new_list))
        elif raw == "виден":
            if bool(old) != bool(new):
                out.append((field, bool(old), bool(new)))
        elif _text(old) != _text(new) and _text(old) and _text(new):
            out.append((field, _text(old), _text(new)))
    return out


def _unit_shots(shots: list[dict[str, Any]]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = defaultdict(list)
    for index, shot in enumerate(shots):
        for unit in shot.get("логика_ids") or []:
            if isinstance(unit, int):
                out[unit].append(index)
    return out


def _target_index(shots: list[dict[str, Any]], unit: int, unit_shots: Mapping[int, list[int]]) -> int | None:
    indexes = list(unit_shots.get(unit) or [])
    if not indexes:
        return None
    target = indexes[0] + 1
    return target if target < len(shots) else None


def _uses_code(shot: Mapping[str, Any] | None, code: str) -> bool:
    if not shot:
        return False
    for field in ("кто_где", "позы"):
        if f"({code})" in _text(shot.get(field)):
            return True
    return False


def _map_character_code(shot: Mapping[str, Any] | None, card: Mapping[str, Any], code: str) -> str:
    """Сопоставить код персонажа с тем, что реально используется в шоте.

    В карточке Пространства после надевания может стоять вариант ``c04``, а
    шот по-прежнему пишет базовый ``c01`` + ``appearance: c01 → c04``. Не
    дублируем изменения для обоих кодов: выбираем тот, который есть в шоте.
    """
    if not shot:
        return code
    base = _variant_base(card, code)
    if base and _uses_code(shot, base) and not _uses_code(shot, code):
        return base
    if not base:
        for variant, person in _char_map(card.get("после")).items():
            name = _text(person.get("имя"))
            if variant != code and f"(вариация {code})" in name:
                if _uses_code(shot, variant) and not _uses_code(shot, code):
                    return variant
    return code


def _has_change(shot: Mapping[str, Any], entity: str, field: str) -> bool:
    for change in ((shot.get("пространство") or {}).get("changes") or []):
        if str(change.get("entity")) == entity and str(change.get("field")) == field:
            return True
    return False


def _has_any_change(shot: Mapping[str, Any], entity: str) -> bool:
    return any(
        str(change.get("entity")) == entity
        for change in ((shot.get("пространство") or {}).get("changes") or [])
    )


def _space(shot: dict[str, Any]) -> dict[str, Any]:
    space = shot.get("пространство")
    if not isinstance(space, dict):
        space = {"initial": {}, "changes": []}
        shot["пространство"] = space
    if not isinstance(space.get("initial"), dict):
        space["initial"] = {}
    if not isinstance(space.get("changes"), list):
        space["changes"] = []
    return space


def _append_change(
    shot: dict[str, Any],
    entity: str,
    field: str,
    old: Any,
    new: Any,
    action: str,
) -> bool:
    if _has_change(shot, entity, field):
        return False
    space = _space(shot)
    space["changes"].append(
        {"entity": entity, "field": field, "from": copy.deepcopy(old), "to": copy.deepcopy(new), "action": action}
    )
    return True


def _existing_any(shots: list[dict[str, Any]], indexes: list[int], entity: str, field: str) -> bool:
    return any(_has_change(shots[i], entity, field) for i in indexes if 0 <= i < len(shots))


def _variant_base(card: Mapping[str, Any], variant: str) -> str | None:
    after = _char_map(card.get("после"))
    person = after.get(variant) or {}
    name = _text(person.get("имя"))
    match = re.search(r"вариац\w*\s+(c\d{2,})", name, re.IGNORECASE)
    if match:
        return match.group(1)
    before = _char_map(card.get("до"))
    if len(before) == 1 and len(after) == 1:
        return next(iter(before))
    old = set(before) - set(after)
    if len(old) == 1:
        return next(iter(old))
    return None


def _worn_transition(cards: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Код надетой вещи → карточка/база/вариант/название первого надевания."""
    out: dict[str, dict[str, Any]] = {}
    for card in cards or []:
        before = _item_map(card.get("до"))
        after = _item_map(card.get("после"))
        for code, item in after.items():
            if code in out:
                continue
            old = before.get(code)
            if _is_worn(item) and (old is None or not _is_worn(old)):
                variant = _text(item.get("у_кого"))
                base = _variant_base(card, variant) if variant else None
                if not base:
                    before_chars = set(_char_map(card.get("до")))
                    after_chars = set(_char_map(card.get("после")))
                    old_chars = before_chars - after_chars
                    if len(old_chars) == 1:
                        base = next(iter(old_chars))
                out[code] = {
                    "card": card,
                    "base": base,
                    "variant": variant,
                    "name": _text(item.get("название")) or code,
                }
    return out


def _remove_item_changes(shot: dict[str, Any], code: str) -> int:
    space = shot.get("пространство")
    if not isinstance(space, dict):
        return 0
    changes = space.get("changes")
    if not isinstance(changes, list):
        return 0
    kept = [change for change in changes if str(change.get("entity")) != code]
    removed = len(changes) - len(kept)
    space["changes"] = kept
    return removed


def _add_change_to_target(
    shots: list[dict[str, Any]],
    unit_shots: Mapping[int, list[int]],
    unit: int,
    entity: str,
    field: str,
    old: Any,
    new: Any,
    action: str,
) -> tuple[bool, str | None]:
    indexes = list(unit_shots.get(unit) or [])
    if not indexes:
        return False, "у звена нет шотов"
    if _existing_any(shots, indexes, entity, field):
        return False, None
    target = _target_index(shots, unit, unit_shots)
    if target is None:
        return False, "у звена нет следующего старта"
    if _has_change(shots[target], entity, field):
        return False, None
    _append_change(shots[target], entity, field, old, new, action)
    return True, shots[target].get("id")


def _missing_changes(
    shots: list[dict[str, Any]],
    cards: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_order = _cards_by_order(cards)
    units = _unit_shots(shots)
    missing: list[dict[str, Any]] = []
    for order, card in by_order.items():
        before_items, after_items = _item_map(card.get("до")), _item_map(card.get("после"))
        for code in set(before_items) | set(after_items):
            old, new = before_items.get(code), after_items.get(code)
            if not old or not new or _is_worn(old) or _is_worn(new):
                continue
            for field, old_value, new_value in _item_fields(old, new):
                indexes = units.get(order) or []
                if _existing_any(shots, indexes, code, field):
                    continue
                target = _target_index(shots, order, units)
                if target is not None and _has_change(shots[target], code, field):
                    continue
                missing.append(
                    {
                        "звено": order,
                        "сущность": code,
                        "поле": field,
                        "кадр": shots[target].get("id") if target is not None else None,
                        "причина": "нет перехода предмета из карточки Пространства",
                    }
                )
        before_chars, after_chars = _char_map(card.get("до")), _char_map(card.get("после"))
        target_index = _target_index(shots, order, units)
        target_shot = shots[target_index] if target_index is not None else None
        for code in set(before_chars) & set(after_chars):
            mapped = _map_character_code(target_shot, card, code)
            for field, old_value, new_value in _char_fields(before_chars[code], after_chars[code]):
                indexes = units.get(order) or []
                if _existing_any(shots, indexes, mapped, field):
                    continue
                if target_shot is not None and _has_change(target_shot, mapped, field):
                    continue
                missing.append(
                    {
                        "звено": order,
                        "сущность": mapped,
                        "поле": field,
                        "кадр": target_shot.get("id") if target_shot is not None else None,
                        "причина": "нет перехода персонажа из карточки Пространства",
                    }
                )
        # Вариант внешности: базовый код исчез, вариант появился.
        gone = set(before_chars) - set(after_chars)
        came = set(after_chars) - set(before_chars)
        for variant in came:
            base = _variant_base(card, variant)
            if not base or base not in gone:
                continue
            indexes = units.get(order) or []
            if _existing_any(shots, indexes, base, "appearance"):
                continue
            target = _target_index(shots, order, units)
            if target is not None and _has_change(shots[target], base, "appearance"):
                continue
            missing.append(
                {
                    "звено": order,
                    "сущность": base,
                    "поле": "appearance",
                    "кадр": shots[target].get("id") if target is not None else None,
                    "причина": "вариант внешности не записан",
                }
            )
    return missing


def _repair_changes(
    shots: list[dict[str, Any]],
    cards: list[dict[str, Any]],
    repairs: list[dict[str, Any]],
    unresolved: list[dict[str, Any]],
) -> None:
    by_order = _cards_by_order(cards)
    units = _unit_shots(shots)
    for order, card in by_order.items():
        action = _text(card.get("действие")) or "В предыдущем шоте."
        before_items, after_items = _item_map(card.get("до")), _item_map(card.get("после"))
        for code in set(before_items) | set(after_items):
            old, new = before_items.get(code), after_items.get(code)
            if not old or not new or _is_worn(old) or _is_worn(new):
                continue
            for field, old_value, new_value in _item_fields(old, new):
                ok, target = _add_change_to_target(
                    shots, units, order, code, field, old_value, new_value, action
                )
                if ok:
                    repairs.append(
                        {
                            "сцена": shots[0].get("сцена"),
                            "кадр": target,
                            "поле": f"пространство.changes[{code}.{field}]",
                            "было": None,
                            "стало": f"{old_value} → {new_value}",
                            "почему": "Добавлен переход предмета из карточки Пространства.",
                        }
                    )
                elif target:
                    unresolved.append(
                        {"сцена": shots[0].get("сцена"), "звено": order, "проблема": target}
                    )
        before_chars, after_chars = _char_map(card.get("до")), _char_map(card.get("после"))
        target_index = _target_index(shots, order, units)
        target_shot = shots[target_index] if target_index is not None else None
        for code in set(before_chars) & set(after_chars):
            mapped = _map_character_code(target_shot, card, code)
            for field, old_value, new_value in _char_fields(before_chars[code], after_chars[code]):
                ok, target = _add_change_to_target(
                    shots, units, order, mapped, field, old_value, new_value, action
                )
                if ok:
                    repairs.append(
                        {
                            "сцена": shots[0].get("сцена"),
                            "кадр": target,
                            "поле": f"пространство.changes[{mapped}.{field}]",
                            "было": None,
                            "стало": f"{old_value} → {new_value}",
                            "почему": "Добавлен переход персонажа из карточки Пространства.",
                        }
                    )
                elif target:
                    unresolved.append(
                        {"сцена": shots[0].get("сцена"), "звено": order, "проблема": target}
                    )
        gone = set(before_chars) - set(after_chars)
        came = set(after_chars) - set(before_chars)
        for variant in came:
            base = _variant_base(card, variant)
            if not base or base not in gone:
                continue
            ok, target = _add_change_to_target(
                shots, units, order, base, "appearance", base, variant, action
            )
            if ok:
                repairs.append(
                    {
                        "сцена": shots[0].get("сцена"),
                        "кадр": target,
                        "поле": f"пространство.changes[{base}.appearance]",
                        "было": base,
                        "стало": variant,
                        "почему": "Добавлена смена варианта внешности.",
                    }
                )


def _variant_base_map(cards: list[dict[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for card in cards or []:
        for side in ("до", "после"):
            for code, person in _char_map(card.get(side)).items():
                match = re.search(r"\(вариац\w*\s+(c\d{2,})\)", _text(person.get("имя")), re.IGNORECASE)
                if match:
                    out[code] = match.group(1)
    return out


def _used_character_codes(shot: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    for field in ("кто_где", "позы"):
        out.update(re.findall(r"\(([a-z]\d{2,})\)", _text(shot.get(field)), re.IGNORECASE))
    return out


def _remove_variant_duplicates(
    shots: list[dict[str, Any]],
    cards: list[dict[str, Any]],
    repairs: list[dict[str, Any]],
) -> None:
    variants = _variant_base_map(cards)
    if not variants:
        return
    for shot in shots:
        used = _used_character_codes(shot)
        space = shot.get("пространство")
        if not isinstance(space, dict) or not isinstance(space.get("changes"), list):
            continue
        kept = []
        removed = []
        for change in space["changes"]:
            entity = str(change.get("entity") or "")
            base = variants.get(entity)
            if base and base in used and entity not in used:
                removed.append(entity)
                continue
            kept.append(change)
        if removed:
            space["changes"] = kept
            repairs.append(
                {
                    "сцена": shot.get("сцена"),
                    "кадр": shot.get("id"),
                    "поле": "пространство.changes",
                    "было": ", ".join(sorted(set(removed))),
                    "стало": "удалены дубли изменений варианта; шот использует базовый код",
                    "почему": "В шоте уже есть базовый код с appearance; изменения варианта дублируют его.",
                }
            )


def _endpoint_diff(start: Mapping[str, Any], end: Mapping[str, Any]) -> dict[str, str]:
    labels = {
        "план": "После действия крупность изменилась.",
        "ракурс": "После действия изменился ракурс.",
        "точка": "После действия изменилась точка камеры.",
        "высота": "После действия изменилась высота камеры.",
        "направление": "После действия изменилось направление камеры.",
        "фокус": "После действия изменился фокус.",
        "видимые": "После действия изменился видимый состав.",
    }
    out: dict[str, str] = {}
    for field, reason in labels.items():
        if start.get(field) != end.get(field):
            out[field] = reason
    return out


def _pair_reason(shot: Mapping[str, Any], card: Mapping[str, Any] | None) -> str:
    action = _text((card or {}).get("действие") or shot.get("действие"))
    if action:
        return (
            "В начале показано исходное состояние; после действия — результат: "
            + action[:220]
        )
    return "Начало и результат действия — два разных читаемых состояния; одно изображение не покажет оба."


def _significant_action(shot: Mapping[str, Any], card: Mapping[str, Any] | None) -> bool:
    action = _text(shot.get("действие")).lower()
    if _is_fixation(shot):
        return False
    if any(word in action for word in _STRONG_ACTION_WORDS):
        return True
    if not card:
        return False
    before_items, after_items = _item_map(card.get("до")), _item_map(card.get("после"))
    for code in set(before_items) & set(after_items):
        if _is_worn(before_items[code]) or _is_worn(after_items[code]):
            continue
        if _item_fields(before_items[code], after_items[code]):
            return True
    before_chars, after_chars = _char_map(card.get("до")), _char_map(card.get("после"))
    for code in set(before_chars) & set(after_chars):
        fields = {field for field, _, _ in _char_fields(before_chars[code], after_chars[code])}
        if fields & {"appearance", "visible", "holding"}:
            return True
    return False


def _promote_pairs(
    shots: list[dict[str, Any]],
    cards: list[dict[str, Any]],
    repairs: list[dict[str, Any]],
) -> None:
    by_order = _cards_by_order(cards)
    for index in range(len(shots) - 1):
        shot = shots[index]
        nxt = shots[index + 1]
        cam = shot.get("съемка")
        if not isinstance(cam, dict) or cam.get("точность") != "одна картинка":
            continue
        card = _first_card(shot, by_order)
        if not _significant_action(shot, card):
            continue
        start = cam.get("начало")
        nxt_start = ((nxt.get("съемка") or {}).get("начало"))
        if not isinstance(start, dict) or not isinstance(nxt_start, dict):
            continue
        diff = _endpoint_diff(start, nxt_start)
        cam["точность"] = "старт/конец"
        cam["конец"] = copy.deepcopy(nxt_start)
        cam["причина_пары"] = _pair_reason(shot, card)
        cam["изменения"] = diff
        splice = cam.get("стык")
        if isinstance(splice, dict):
            splice["тип"] = "продолжение композиции"
            splice["причина"] = "Конец пары совпадает с началом следующего кадра; действие продолжается."
        repairs.append(
            {
                "сцена": shot.get("сцена"),
                "кадр": shot.get("id"),
                "поле": "съемка.точность",
                "было": "одна картинка",
                "стало": "старт/конец",
                "почему": "Значимая смена состояния: " + _text(shot.get("действие"))[:180],
            }
        )


def _movement_for(shot: Mapping[str, Any]) -> str:
    action = _text(shot.get("действие")).lower()
    plan = _text(((shot.get("съемка") or {}).get("начало") or {}).get("план")).lower()
    if any(word in action for word in ("идёт", "идет", "бежит", "проходит", "выходит", "входит", "едет", "поднимается", "спускается", "приземляется", "взлетает", "летит")):
        return (
            "Сопровождение: камера плавно движется вслед за действием, сохраняя читаемый масштаб; "
            "темп умеренный; начало — вместе с началом движения; окончание — когда действие достигает новой точки."
        )
    if any(word in action for word in ("открывает", "закрывает", "раскрывает", "захлопывает", "надевает", "снимает", "берёт", "берет", "кладёт", "кладет", "передаёт", "передает", "извлекает", "вынимает", "вонзает", "пронзает", "ударяет", "бросает")):
        return (
            "Наезд: камера плавно приближается к предмету действия, усиливая акцент на изменении; "
            "темп умеренный; начало — на исходном состоянии; окончание — на результате."
        )
    if any(word in action for word in ("поворачивается", "разворачивается", "оглядывается")):
        return (
            "Панорама: камера плавно поворачивается вслед за сменой направления внимания; "
            "темп умеренный; начало — на исходном взгляде; окончание — на новой цели."
        )
    if plan in ("деталь", "крупный"):
        return (
            "Наезд: камера плавно уточняет деталь; темп медленный; начало — на общем контексте; "
            "окончание — на значимой детали."
        )
    if plan in ("общий", "дальний"):
        return (
            "Боковой проезд: камера плавно раскрывает расстановку и путь; темп умеренный; "
            "начало — на исходной точке; окончание — на новом ориентире."
        )
    return (
        "Наезд: камера плавно смещает акцент на действие; темп умеренный; начало — на исходном состоянии; "
        "окончание — на результате."
    )


def _ensure_continuous_transitions(
    shots: list[dict[str, Any]],
    repairs: list[dict[str, Any]],
) -> None:
    if len(shots) < 3:
        return
    if any(
        ((shot.get("съемка") or {}).get("стык") or {}).get("тип") == "непрерывный переход"
        for shot in shots
    ):
        return
    candidates = []
    for index, shot in enumerate(shots[:-1]):
        cam = shot.get("съемка") or {}
        splice = cam.get("стык") or {}
        movement = _text(cam.get("движение")).lower()
        if movement.startswith("удержание") or not movement:
            continue
        if splice.get("тип") not in ("склейка", "продолжение композиции"):
            continue
        candidates.append((index, shot, cam, splice))
    if not candidates:
        return
    # Один осмысленный непрерывный переход на сцену; не трогаем последний стык.
    index, shot, cam, splice = candidates[0]
    nxt = shots[index + 1]
    old_type = splice.get("тип")
    splice["тип"] = "непрерывный переход"
    splice["причина"] = (
        f"Камера продолжает движение из кадра {shot.get('id')} в кадр {nxt.get('id')} "
        "по свободному пути; действие не прерывается, важный момент не теряется."
    )
    repairs.append(
        {
            "сцена": shot.get("сцена"),
            "кадр": shot.get("id"),
            "поле": "съемка.стык.тип",
            "было": old_type,
            "стало": "непрерывный переход",
            "почему": "В сцене не было ни одного непрерывного перехода; камера уже движется, путь свободен.",
        }
    )


def _ensure_movement(shots: list[dict[str, Any]], repairs: list[dict[str, Any]]) -> None:
    if len(shots) < 2:
        return
    moving = [
        shot for shot in shots
        if not _text((shot.get("съемка") or {}).get("движение")).lower().startswith("удержание")
    ]
    if moving:
        return
    candidates = [
        shot for shot in shots
        if not _is_fixation(shot) and isinstance(shot.get("съемка"), dict)
    ]
    if not candidates:
        # Вся сцена — фиксации/реакции. Но полностью статичная сцена длиннее
        # одного кадра всё равно должна получить один осмысленный акцент.
        candidates = [
            shot for shot in shots[:-1] if isinstance(shot.get("съемка"), dict)
        ]
    if not candidates:
        return
    # Один-два осмысленных движения на сцену; не трогаем фиксации результата.
    for shot in candidates[: 2 if len(shots) >= 8 else 1]:
        cam = shot["съемка"]
        cam["движение"] = _movement_for(shot)
        repairs.append(
            {
                "сцена": shot.get("сцена"),
                "кадр": shot.get("id"),
                "поле": "съемка.движение",
                "было": "Удержание позиции",
                "стало": cam["движение"],
                "почему": "Вся сцена была статичной; добавлено осмысленное движение камеры.",
            }
        )


def _worn_duplicates(shots: list[dict[str, Any]], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_order = _cards_by_order(cards)
    out: list[dict[str, Any]] = []
    for shot in shots:
        card = _first_card(shot, by_order)
        if not card:
            continue
        worn = {
            code for code, item in _item_map(card.get("до")).items() if _is_worn(item)
        }
        for code in shot.get("предметы") or []:
            if str(code) in worn:
                out.append({"сцена": shot.get("сцена"), "кадр": shot.get("id"), "предмет": str(code)})
    return out


def audit_scene(
    shots: list[dict[str, Any]],
    cards: list[dict[str, Any]],
) -> dict[str, Any]:
    moving = [
        shot for shot in shots
        if not _text((shot.get("съемка") or {}).get("движение")).lower().startswith("удержание")
    ]
    pairs = [
        shot for shot in shots
        if (shot.get("съемка") or {}).get("точность") == "старт/конец"
    ]
    continuous = [
        shot for shot in shots
        if ((shot.get("съемка") or {}).get("стык") or {}).get("тип") == "непрерывный переход"
    ]
    missing = _missing_changes(shots, cards)
    return {
        "кадров": len(shots),
        "пар": len(pairs),
        "статичных": len(shots) - len(moving),
        "движущихся": len(moving),
        "непрерывных_переходов": len(continuous),
        "вся_сцена_статична": len(shots) > 1 and not moving,
        "дубли_надетых_предметов": _worn_duplicates(shots, cards),
        "недостающих_переходов": missing,
    }


def _repair_space_cards(cards: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Убрать надетую вещь из отдельных предметов после надевания.

    В карточке надевания вещь остаётся в ``до`` (она ещё существует как
    отдельный предмет) и исчезает из ``после``; во всех следующих карточках её
    уже нет. Персонаж при этом остаётся в варианте внешности.
    """
    out = copy.deepcopy(cards)
    repairs: list[dict[str, Any]] = []
    transition: dict[str, int] = {}
    for index, card in enumerate(out):
        before = _item_map(card.get("до"))
        after = _item_map(card.get("после"))
        for code, item in after.items():
            if code in transition:
                continue
            old = before.get(code)
            if _is_worn(item) and (old is None or not _is_worn(old)):
                transition[code] = index
    if not transition:
        return out, repairs
    for code, index in transition.items():
        name = ""
        for card in out:
            item = _item_map(card.get("после")).get(code) or _item_map(card.get("до")).get(code)
            if item:
                name = _text(item.get("название")) or code
                break
        # Удаляем из after карточки надевания и из both всех следующих карточек.
        for card_index, card in enumerate(out):
            if card_index < index:
                continue
            for side in ("до", "после"):
                if card_index == index and side == "до":
                    continue
                section = card.get(side)
                if not isinstance(section, dict):
                    continue
                items = section.get("предметы")
                if not isinstance(items, list):
                    continue
                kept = [item for item in items if not (isinstance(item, Mapping) and str(item.get("код")) == code)]
                if len(kept) != len(items):
                    section["предметы"] = kept
                    repairs.append(
                        {
                            "сцена": card.get("сцена") or None,
                            "поле": f"пространственные_кадры[{card.get('id')}].{side}.предметы",
                            "было": code,
                            "стало": "удалён из отдельных предметов",
                            "почему": f"«{name}» надето и стало частью внешности персонажа.",
                        }
                    )
    return out, repairs


def _clean_visible_codes(
    shots: list[dict[str, Any]],
    valid_codes: set[str] | None,
    repairs: list[dict[str, Any]],
) -> None:
    if not valid_codes:
        return
    for shot in shots:
        cam = shot.get("съемка")
        if not isinstance(cam, dict):
            continue
        for side in ("начало", "конец"):
            endpoint = cam.get(side)
            if not isinstance(endpoint, dict) or not isinstance(endpoint.get("видимые"), list):
                continue
            kept = []
            removed: list[str] = []
            for item in endpoint["видимые"]:
                code = item.get("код") if isinstance(item, Mapping) else None
                if isinstance(code, str) and code in valid_codes:
                    kept.append(item)
                else:
                    removed.append(repr(code))
            if removed:
                endpoint["видимые"] = kept
                repairs.append(
                    {
                        "сцена": shot.get("сцена"),
                        "кадр": shot.get("id"),
                        "поле": f"съемка.{side}.видимые",
                        "было": ", ".join(removed),
                        "стало": "невалидные/пустые коды удалены",
                        "почему": "Видимый персонаж должен иметь код из реестра персонажей.",
                    }
                )


def _repair_shots(
    shots: list[dict[str, Any]],
    cards: list[dict[str, Any]],
    repairs: list[dict[str, Any]],
    unresolved: list[dict[str, Any]],
    *,
    with_camera: bool = True,
    valid_codes: set[str] | None = None,
) -> list[dict[str, Any]]:
    out = copy.deepcopy(shots)
    _clean_visible_codes(out, valid_codes, repairs)
    by_order = _cards_by_order(cards)
    units = _unit_shots(out)
    worn = _worn_transition(cards)
    first_removed: dict[str, dict[str, Any]] = {}
    # 1. Надетый предмет перестаёт быть отдельным предметом.
    for shot in out:
        card = _first_card(shot, by_order)
        if not card:
            continue
        start_worn = {
            code for code, item in _item_map(card.get("до")).items() if _is_worn(item)
        }
        for code in list(start_worn):
            items = shot.get("предметы")
            if isinstance(items, list) and code in items:
                shot["предметы"] = [item for item in items if str(item) != code]
                repairs.append(
                    {
                        "сцена": shot.get("сцена"),
                        "кадр": shot.get("id"),
                        "поле": "предметы",
                        "было": code,
                        "стало": "удалён из отдельных предметов",
                        "почему": "Предмет уже надет и стал частью внешности персонажа.",
                    }
                )
            removed = _remove_item_changes(shot, code)
            if removed:
                repairs.append(
                    {
                        "сцена": shot.get("сцена"),
                        "кадр": shot.get("id"),
                        "поле": "пространство.changes",
                        "было": f"{code}: {removed} записей",
                        "стало": "удалено",
                        "почему": "Надетый предмет больше не существует отдельно.",
                    }
                )
            if code not in first_removed:
                first_removed[code] = shot
    # 2. Смена варианта внешности при надевании.
    for code, info in worn.items():
        shot = first_removed.get(code)
        if shot is None:
            continue
        base, variant = info.get("base"), info.get("variant")
        if not base or not variant:
            continue
        if not _has_change(shot, base, "appearance"):
            _append_change(
                shot,
                base,
                "appearance",
                base,
                variant,
                f"В предыдущем шоте персонаж надел «{info.get('name')}»; внешность сменилась на вариант {variant}.",
            )
            repairs.append(
                {
                    "сцена": shot.get("сцена"),
                    "кадр": shot.get("id"),
                    "поле": f"пространство.changes[{base}.appearance]",
                    "было": base,
                    "стало": variant,
                    "почему": "Надетый предмет меняет вариант внешности персонажа.",
                }
            )
    # 3. Остальные переходы из карточек Пространства.
    _repair_changes(out, cards, repairs, unresolved)
    _remove_variant_duplicates(out, cards, repairs)
    # 4. Пары на значимых сменах состояния.
    if with_camera:
        _promote_pairs(out, cards, repairs)
        # 5. Если вся сцена статична — добавить осмысленное движение.
        _ensure_movement(out, repairs)
        # 6. Если сцена идёт без единого непрерывного перехода — добавить его
        # там, где камера уже движется и путь свободен.
        _ensure_continuous_transitions(out, repairs)
    return out


def _validate(shots: list[dict[str, Any]], registry: list[dict[str, Any]]) -> list[str]:
    issues: list[str] = []
    try:
        from app.services.plan_cinema.shot_filming import filming_problems
        from app.services.plan_cinema.shot_state import sparse_shot_problems

        issues.extend(filming_problems(shots, registry, require_mode=True, validate_character_codes=False))
        issues.extend(sparse_shot_problems(shots))
    except Exception as exc:  # noqa: BLE001 — проверка не должна ронять ноду
        issues.append(f"валидатор недоступен: {exc}")
    return issues


async def run(session: Any, project: Any, *, node_key: str) -> dict[str, Any]:
    """Проверить и починить все сцены, записать HTML-отчёт."""
    from app.services.plan_cinema import apply
    from app.services.plan_cinema import shots_audit_report

    frames = await apply.load_scenes(session, project)
    characters = await apply.load_characters(session, project)
    registry = list(characters.values())
    scene_reports: list[dict[str, Any]] = []
    repairs: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    before_totals = {
        "кадров": 0, "пар": 0, "статичных": 0, "движущихся": 0,
        "непрерывных_переходов": 0, "дублей_надетых_предметов": 0, "недостающих_переходов": 0,
    }
    after_totals = {
        "кадров": 0, "пар": 0, "статичных": 0, "движущихся": 0,
        "непрерывных_переходов": 0, "дублей_надетых_предметов": 0, "недостающих_переходов": 0,
    }
    for frame in frames:
        attrs = dict(frame.attrs or {})
        shots = [row for row in (attrs.get("кадры") or []) if isinstance(row, dict)]
        cards = [row for row in (attrs.get("пространственные_кадры") or []) if isinstance(row, dict)]
        if not shots:
            continue
        before = audit_scene(shots, cards)
        new_cards, space_repairs = _repair_space_cards(cards)
        scene_repairs: list[dict[str, Any]] = []
        scene_unresolved: list[dict[str, Any]] = []
        new_shots = _repair_shots(
            shots, cards, scene_repairs, scene_unresolved, valid_codes=set(characters)
        )
        issues = _validate(new_shots, registry)
        if issues:
            # Камерные/парные правки могли не пройти структурную проверку.
            # Пробуем ещё раз без камеры/пар, сохраняя предметные и
            # костюмные исправления. Если и это не проходит — откатываем
            # сцену к исходным кадрам и фиксируем причину в отчёте.
            fallback_repairs: list[dict[str, Any]] = []
            fallback_unresolved: list[dict[str, Any]] = []
            fallback = _repair_shots(
                shots, cards, fallback_repairs, fallback_unresolved, with_camera=False,
                valid_codes=set(characters),
            )
            fallback_issues = _validate(fallback, registry)
            if fallback_issues:
                new_shots = copy.deepcopy(shots)
                scene_repairs = []
                scene_unresolved.append(
                    {"сцена": frame.number, "проблема": "Правки не применены: " + "; ".join(fallback_issues[:4])}
                )
            else:
                new_shots = fallback
                scene_repairs = fallback_repairs
                scene_unresolved = fallback_unresolved
                scene_unresolved.append(
                    {
                        "сцена": frame.number,
                        "проблема": "Камерные/парные правки не применены: " + "; ".join(issues[:4]),
                    }
                )
        after = audit_scene(new_shots, new_cards)
        passport = ""
        passport_block = attrs.get("паспорт_локации")
        if isinstance(passport_block, dict):
            passport = _text(passport_block.get("description"))
        elif isinstance(passport_block, str):
            passport = _text(passport_block)
        has_capsules = any(
            str(item.get("код")) == "p13"
            for card in new_cards
            for side in ("до", "после")
            for item in ((card.get(side) or {}).get("предметы") or [])
            if isinstance(item, Mapping)
        )
        exclusion_repairs: list[dict[str, Any]] = []
        if has_capsules and "капсул" in passport.lower():
            excluded = [str(x) for x in (attrs.get("фон_исключить") or [])]
            if "десантные капсулы" not in excluded:
                excluded.append("десантные капсулы")
                attrs["фон_исключить"] = excluded
                exclusion_repairs.append(
                    {
                        "сцена": frame.number,
                        "поле": "attrs.фон_исключить",
                        "было": "—",
                        "стало": "десантные капсулы",
                        "почему": (
                            "Капсулы динамические: они приземляются, открываются и взлетают. "
                            "Их нельзя запекать в фон; нода Фоны получит список исключений."
                        ),
                    }
                )
            # После передачи исключения в следующую ноду это уже не открытая
            # ошибка данных, а решённый риск фона.
        if after.get("вся_сцена_статична"):
            scene_unresolved.append(
                {
                    "сцена": frame.number,
                    "проблема": "После проверки сцена осталась полностью статичной — нужен ручной выбор движения камеры.",
                }
            )
        for key in before_totals:
            if key == "дублей_надетых_предметов":
                before_totals[key] += len(before.get("дубли_надетых_предметов") or [])
                after_totals[key] += len(after.get("дубли_надетых_предметов") or [])
            elif key == "недостающих_переходов":
                before_totals[key] += len(before.get("недостающих_переходов") or [])
                after_totals[key] += len(after.get("недостающих_переходов") or [])
            else:
                before_totals[key] += int(before.get(key) or 0)
                after_totals[key] += int(after.get(key) or 0)
        changed_shots = new_shots != shots
        changed_cards = new_cards != cards
        changed_exclusion = bool(exclusion_repairs)
        if changed_shots or changed_cards or changed_exclusion:
            patch: dict[str, Any] = {}
            if changed_shots:
                patch["кадры"] = new_shots
            if changed_cards:
                patch["пространственные_кадры"] = new_cards
            if changed_exclusion:
                patch["фон_исключить"] = attrs.get("фон_исключить") or []
            await apply.write_scene_attrs(session, project, str(frame.uuid), patch)
        for row in scene_unresolved:
            row["сцена"] = frame.number
        for row in space_repairs:
            row["сцена"] = frame.number
        repairs.extend(scene_repairs)
        repairs.extend(space_repairs)
        repairs.extend(exclusion_repairs)
        unresolved.extend(scene_unresolved)
        scene_reports.append(
            {
                "номер": frame.number,
                "место": _text(attrs.get("место")),
                "паспорт": passport,
                "кадров": len(new_shots),
                "до": before,
                "после": after,
                "кадры": new_shots,
                "пространственные_кадры": new_cards,
                "исправления": scene_repairs + space_repairs + exclusion_repairs,
                "нерешённое": scene_unresolved,
            }
        )
    await session.commit()
    payload = {
        "проект": getattr(project, "id", None),
        "создан": datetime.now(timezone.utc).isoformat(),
        "итоги_до": before_totals,
        "итоги_после": after_totals,
        "исправлений": len(repairs),
        "нерешённых": len(unresolved),
        "исправления": repairs,
        "нерешённое": unresolved,
        "сцены": scene_reports,
    }
    report_path = shots_audit_report.write_report(project, payload)
    artifact = apply.save_artifact(
        project,
        node_key,
        "shots_audit_report.json",
        {
            "итоги_до": before_totals,
            "итоги_после": after_totals,
            "исправлений": len(repairs),
            "нерешённых": len(unresolved),
            "html": str(report_path),
        },
    )
    return {
        "reply_text": (
            f"проверка шотов: сцен {len(scene_reports)}, кадров {after_totals.get('кадров', 0)}, "
            f"пар {before_totals.get('пар', 0)}→{after_totals.get('пар', 0)}, "
            f"статичных {before_totals.get('статичных', 0)}→{after_totals.get('статичных', 0)}, "
            f"исправлений {len(repairs)}, нерешённых {len(unresolved)}; отчёт {report_path.name}"
        ),
        "output_paths": [report_path, artifact],
        "payload": payload,
    }
