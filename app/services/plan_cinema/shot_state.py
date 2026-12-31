"""Sparse persisted spatial facts; materialized state exists only in returned copies."""
from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from typing import Any

FIELDS = frozenset({"zone", "facing", "pose", "holding", "visible", "appearance", "door"})
_CHANGE = {"entity", "field", "from", "to", "action"}
#: Слова, которыми модель может описать видимость вместо bool. Скрытность
#: важнее: «не виден», «скрыт», «за кадром» → False, остальное → True.
_VISIBLE_FALSE = (
    "не виден", "не видна", "не видно", "не видны", "невидим", "невидима",
    "невидимо", "невидимы", "скрыт", "скрыта", "скрыто", "скрыты", "скрывает",
    "отсутств", "вне кадра", "за кадром", "закрыт", "false", "нет",
)


def _visible_flag(value: Any) -> bool | None:
    """BOOL для ``visible``: bool, 0/1 или осмысленная строка; иначе None."""
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if not low:
            return None
        if any(token in low for token in _VISIBLE_FALSE):
            return False
        return True
    return None


def _holding_codes(value: Any) -> list[str] | None:
    """Массив кодов предметов из того, что реально пишет модель.

    Контракт — список кодов (``["p09"]``), но модель регулярно кладёт строку
    («p09», «p09, p11», «держит p09»), пустую строку/«ничего» или объект
    ``{"p09": "клинок"}``. Нормализуем это, чтобы форма ответа не роняла всю
    сцену и не запускала бесконечные повторы; список кодов остаётся списком.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        if all(isinstance(code, str) and code.strip() for code in value):
            return [code.strip() for code in value]
        return None
    if isinstance(value, Mapping):
        codes = [str(code).strip() for code in value if str(code).strip()]
        return codes or []
    if isinstance(value, str):
        text = value.strip()
        if not text or text.casefold() in {
            "ничего", "пусто", "нет", "нет предметов", "ничего не держит",
            "руки свободны", "без предметов", "none", "null", "-", "—", "[]",
        }:
            return []
        codes = re.findall(r"\bp\d+\b", text, flags=re.IGNORECASE)
        if codes:
            return list(dict.fromkeys(codes))
        parts = [part.strip(" .;") for part in re.split(r"[,;]|\s+и\s+", text) if part.strip(" .;")]
        return parts or None
    return None


def _validate_state(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"shot state: {label} must be an object")
    result = copy.deepcopy(dict(value))
    for entity, fields in result.items():
        if not isinstance(entity, str) or not entity.strip() or not isinstance(fields, Mapping) or not fields or set(fields) - FIELDS:
            raise ValueError(f"shot state: {label} invalid entity/fields")
        for field, item in fields.items():
            if field == "holding":
                coerced = _holding_codes(item)
                valid = coerced is not None
                if valid:
                    result[entity][field] = coerced
            elif field == "visible":
                visible_coerced = _visible_flag(item)
                valid = visible_coerced is not None
                if valid:
                    result[entity][field] = visible_coerced
            else:
                valid = isinstance(item, str) and bool(item.strip())
            if not valid:
                raise ValueError(f"shot state: {label} invalid {entity}.{field}")
    return result


def _prepare(shots: Sequence[Mapping[str, Any]], initial_state: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(shots, Sequence) or isinstance(shots, (str, bytes)) or not shots:
        raise ValueError("shot state: nonempty shot sequence required")
    current = _validate_state(initial_state or {}, "scene initial")
    result = []
    ids: set[str] = set()
    for source in shots:
        if not isinstance(source, Mapping) or not isinstance(source.get("id"), str) or not source["id"].strip() or source["id"] in ids:
            raise ValueError("shot state: unique nonempty shot ids required")
        ids.add(source["id"])
        shot = copy.deepcopy(dict(source))
        space = shot.get("пространство")
        if not isinstance(space, Mapping):
            raise ValueError("shot state: пространство required")
        space = copy.deepcopy(dict(space))
        declared = _validate_state(space["state"], "legacy state") if "state" in space else None
        initial = _validate_state(space.get("initial", {}), "initial")
        changes = space.get("changes")
        if not isinstance(changes, list):
            raise ValueError("shot state: changes list required")
        normalized = []
        for change in changes:
            if not isinstance(change, Mapping) or set(change) != _CHANGE:
                raise ValueError("shot state: invalid incoming change")
            entity, field = change["entity"], change["field"]
            if not isinstance(entity, str) or not entity.strip() or not isinstance(field, str) or field not in FIELDS:
                raise ValueError("shot state: invalid change entity/field")
            target = _validate_state(
                {entity: {field: change["to"]}}, "change target"
            )[entity][field]
            if change["from"] is None:
                # Legacy synthetic initialisation has no causal event. Convert it
                # to a fact declaration, never retain its made-up action label.
                if current.get(entity, {}).get(field) == target and field not in initial.get(entity, {}):
                    continue
                initial.setdefault(entity, {})[field] = copy.deepcopy(target)
                continue
            source = _validate_state(
                {entity: {field: change["from"]}}, "change source"
            )[entity][field]
            if not isinstance(change["action"], str) or not change["action"].strip():
                raise ValueError("shot state: actual transition needs an action")
            normalized.append(
                {
                    **copy.deepcopy(dict(change)),
                    "from": copy.deepcopy(source),
                    "to": copy.deepcopy(target),
                }
            )
        # Preserve legacy snapshot facts as sparse declarations. Explicit facts
        # and transition targets in this shot take precedence over a snapshot.
        changed = {(change["entity"], change["field"]) for change in normalized}
        for entity, fields in (declared or {}).items():
            for field, value in fields.items():
                if field not in initial.get(entity, {}) and (entity, field) not in changed:
                    if current.get(entity, {}).get(field) != value:
                        initial.setdefault(entity, {})[field] = copy.deepcopy(value)
        for entity, fields in initial.items():
            current.setdefault(entity, {}).update(copy.deepcopy(fields))
        for change in normalized:
            entity, field = change["entity"], change["field"]
            current.setdefault(entity, {})[field] = copy.deepcopy(change["to"])
        space.update(initial=initial, changes=normalized, state=copy.deepcopy(current))
        shot["пространство"] = space
        result.append(shot)
    return result


def sparse_shot_problems(shots: Any) -> list[str]:
    """Strict fresh/checkpoint wire shape; legacy migration is a separate API.

    This checks JSON structure and value types. State continuity and equivalent
    pose/coordinate wording never reject model output.
    """
    if not isinstance(shots, list) or not shots:
        return ["sparse shots: nonempty list required"]
    problems: list[str] = []
    for index, shot in enumerate(shots, 1):
        label = f"sparse shot {index}"
        if not isinstance(shot, Mapping):
            problems.append(f"{label}: shot must be an object")
            continue
        space = shot.get("пространство")
        if not isinstance(space, Mapping) or set(space) != {"initial", "changes"}:
            problems.append(f"{label}: пространство requires exactly initial,changes; persisted state forbidden")
            continue
        try:
            _validate_state(space["initial"], "initial")
        except ValueError as exc:
            problems.append(f"{label}: {exc}")
        changes = space["changes"]
        if not isinstance(changes, list):
            problems.append(f"{label}: changes must be a list")
            continue
        for change in changes:
            if not isinstance(change, Mapping) or set(change) != _CHANGE:
                problems.append(f"{label}: invalid actual change fields")
                continue
            entity, field = change["entity"], change["field"]
            if not isinstance(entity, str) or not entity.strip() or not isinstance(field, str) or field not in FIELDS:
                problems.append(f"{label}: invalid actual change entity/field")
                continue
            if change["from"] is not None:
                try:
                    _validate_state({entity: {field: change["from"]}}, "change source")
                except ValueError as exc:
                    problems.append(f"{label}: {exc}")
            try:
                _validate_state({entity: {field: change["to"]}}, "change target")
            except ValueError as exc:
                problems.append(f"{label}: {exc}")
            if not isinstance(change["action"], str) or not change["action"].strip():
                problems.append(f"{label}: actual transition needs an action")
    return problems


def hydrate_shots(
    shots: Sequence[Mapping[str, Any]], initial_state: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Materialize model facts and transition targets without continuity rejection."""
    return _prepare(shots, initial_state)


def compact_shots(
    shots: Sequence[Mapping[str, Any]], initial_state: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Preserve model facts in sparse storage and remove runtime state copies."""
    rows = _prepare(shots, initial_state)
    for row in rows:
        row["пространство"].pop("state", None)
    return rows
