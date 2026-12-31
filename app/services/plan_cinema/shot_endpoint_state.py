"""Resolve physical still endpoints from materialized incoming START transitions.
Camera descriptions never establish physical world state. No prose action parsing.
"""
from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

_FIELDS = {"zone", "facing", "pose", "holding", "visible", "appearance", "door"}


def _state(card: Mapping[str, Any]) -> dict[str, Any]:
    value = (card.get("пространство") or {}).get("state")
    if not isinstance(value, Mapping):
        raise ValueError("endpoint state: нет materialized START state; перезапустите Шоты")
    for entity, fields in value.items():
        if not isinstance(entity, str) or not isinstance(fields, Mapping) or set(fields) - _FIELDS:
            raise ValueError("endpoint state: invalid entity/fields")
        if "zone" in fields and (not isinstance(fields["zone"], str) or not fields["zone"].strip()):
            raise ValueError("endpoint state: invalid world zone")
        if "holding" in fields and not isinstance(fields["holding"], list):
            raise ValueError("endpoint state: invalid holding")
        if "visible" in fields and type(fields["visible"]) is not bool:
            raise ValueError("endpoint state: invalid visibility")
    return copy.deepcopy(dict(value))


def _apply(state: dict[str, Any], following: Mapping[str, Any]) -> dict[str, Any]:
    changes = (following.get("пространство") or {}).get("changes")
    if not isinstance(changes, list):
        raise ValueError("endpoint state: next START has no incoming changes")
    result = copy.deepcopy(state)
    initial = (following.get("пространство") or {}).get("initial", {})
    if not isinstance(initial, Mapping):
        raise ValueError("endpoint state: invalid incoming initial")
    for entity, fields in initial.items():
        if not isinstance(fields, Mapping):
            raise ValueError("endpoint state: invalid incoming initial fields")
        for field, value in fields.items():
            result.setdefault(entity, {})[field] = copy.deepcopy(value)
    for change in changes:
        if not isinstance(change, Mapping) or set(change) != {"entity", "field", "from", "to", "action"}:
            raise ValueError("endpoint state: invalid incoming change")
        entity, field = change["entity"], change["field"]
        if not isinstance(entity, str) or field not in _FIELDS or not isinstance(change["action"], str) or not change["action"].strip():
            raise ValueError("endpoint state: invalid incoming change entity/field/action")
        result.setdefault(entity, {})[field] = copy.deepcopy(change["to"])
    return result


def endpoint_shot(shot: Mapping[str, Any], attrs: Mapping[str, Any], state: str, *, allow_unproven_end: bool = False) -> dict[str, Any]:
    """Return isolated endpoint world state; END must be proven, never copied blindly."""
    if state == "конец" and (shot.get("съемка") or {}).get("точность") == "одна картинка":
        raise ValueError("END не предусмотрен: одна картинка")
    from app.services.plan_cinema.shot_state import hydrate_shots

    rows = attrs.get("кадры") or []
    if any(isinstance(row, Mapping) and "state" not in (row.get("пространство") or {}) for row in rows):
        rows = hydrate_shots(rows, attrs.get("начальное_состояние"))
    indexes = [i for i, row in enumerate(rows) if isinstance(row, Mapping) and row.get("id") == shot.get("id")]
    if len(indexes) != 1:
        raise ValueError("endpoint state: current shot must resolve uniquely")
    index = indexes[0]
    shot = rows[index]
    current = _state(shot)
    result = copy.deepcopy(dict(shot))
    if state == "начало":
        return result
    if index + 1 < len(rows):
        following = rows[index + 1]
        link = (shot.get("съемка") or {}).get("стык") or {}
        if link.get("следующий") != following.get("id"):
            raise ValueError("endpoint state: next START link is not verified")
        endpoint = _apply(current, following)
        result["кто_где"] = following.get("кто_где", "")
        result["позы"] = following.get("позы", "")
        result["эмоции"] = following.get("эмоции", "")
    else:
        filming = shot.get("съемка") or {}
        # A silent end-of-scene shot is world-static when its verified terminal
        # state equals the current state. New Shots do not emit the legacy
        # `anchor` flag; camera/effects may still move while identity state holds.
        silent = not shot.get("реплики_ids") and not shot.get("реплика_id") and not shot.get("реплика") and not shot.get("реплики")
        link = filming.get("стык") or {}
        static = (silent and link.get("тип") == "конец сцены" and link.get("следующий") is None
                  and attrs.get("конечное_состояние") == current)
        if not static and not allow_unproven_end:
            raise ValueError("endpoint state: последний END не доказан статичным; конечное_состояние само по себе — последний START")
        endpoint = current
    result["пространство"] = {**result.get("пространство", {}), "state": endpoint}
    return result


def world_text(shot: Mapping[str, Any], identities: list[str]) -> str:
    """Canonical identity addresses remain intact until the final appearance substitution."""
    state = _state(shot)
    parts = []
    for identity in identities:
        fields = state.get(identity)
        if not isinstance(fields, Mapping) or not fields.get("zone"):
            # Placement prose is already carried by кто_где. Missing duplicate
            # structured placement must not block image prompt compilation.
            continue
        values = ["место: " + fields["zone"]]
        for field, title in (("facing", "корпус/взгляд"), ("pose", "поза")):
            if field in fields:
                values.append(title + ": " + str(fields[field]))
        if "holding" in fields:
            values.append("держит: " + (", ".join(fields["holding"]) or "ничего"))
        parts.append(identity + " — " + "; ".join(values))
    return ". ".join(parts)
