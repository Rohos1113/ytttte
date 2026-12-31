"""Deterministic zone-based passports, state transitions and camera composition."""
from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

_FIELDS = frozenset({"zone", "facing", "holding", "pose", "visible", "appearance", "door"})


class SpatialContractError(ValueError):
    """Spatial input cannot be materialized without silently changing facts."""


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_passport(passport: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(passport, Mapping):
        return ["passport must be an object"]
    if not _text(passport.get("id")):
        errors.append("passport.id must be nonempty")
    if type(passport.get("revision")) is not int or passport["revision"] < 1:
        errors.append("passport.revision must be a positive integer")
    zones, anchors = passport.get("zones"), passport.get("anchors")
    if not isinstance(zones, list) or not zones:
        errors.append("passport.zones must be a nonempty list")
        zones = []
    if not isinstance(anchors, list):
        errors.append("passport.anchors must be a list")
        anchors = []
    ids: set[str] = set()
    zone_ids: set[str] = set()
    for kind, rows in (("zone", zones), ("anchor", anchors)):
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                errors.append(f"{kind} #{index}: must be an object")
                continue
            ident = row.get("id")
            if not isinstance(ident, str) or not _text(ident):
                errors.append(f"{kind} #{index}: missing id")
            elif ident in ids:
                errors.append(f"duplicate spatial id {ident}")
            else:
                ids.add(ident)
                if kind == "zone":
                    zone_ids.add(ident)
            if not _text(row.get("description")):
                errors.append(f"{kind} #{index}: missing description")
            if kind == "anchor" and (not _text(row.get("zone")) or row["zone"] not in zone_ids):
                errors.append(f"anchor {ident}: unknown zone")
    return errors


def _state_errors(state: Any, zones: set[str], anchors: dict[str, Any], label: str) -> list[str]:
    if not isinstance(state, Mapping):
        return [f"{label}: state must be an object"]
    errors: list[str] = []
    owners: dict[str, str] = {}
    for entity, fields in state.items():
        if not _text(entity) or not isinstance(fields, Mapping):
            errors.append(f"{label}: invalid entity/state {entity!r}")
            continue
        if set(fields) - _FIELDS:
            errors.append(f"{label} {entity}: unknown state fields")
        zone = fields.get("zone")
        if not _text(zone) or zone not in zones:
            errors.append(f"{label} {entity}: unknown/missing zone")
        if entity in anchors and zone != anchors[entity]["zone"]:
            errors.append(f"{label} {entity}: anchor zone cannot change")
        for field, value in fields.items():
            if field == "holding":
                if not isinstance(value, list) or any(not _text(item) for item in value):
                    errors.append(f"{label} {entity}: holding must be a list of ids")
                    continue
                for item in value:
                    if item == entity:
                        errors.append(f"{label} {entity}: cannot hold itself")
                    if item in owners:
                        errors.append(f"{label}: {item} held by both {owners[item]} and {entity}")
                    owners[item] = entity
            elif field == "visible":
                if type(value) is not bool:
                    errors.append(f"{label} {entity}: visible must be boolean")
            elif field in _FIELDS and not _text(value):
                errors.append(f"{label} {entity}: {field} must be nonempty text")
    return errors


def _process(shots: Any, passport: Any, initial_state: Any) -> tuple[list[dict], list[str]]:
    errors = validate_passport(passport)
    if errors:
        return [], errors
    if not isinstance(shots, Sequence) or isinstance(shots, (str, bytes)):
        return [], ["shots must be a sequence"]
    zones = {row["id"] for row in passport["zones"]}
    anchors = {row["id"]: row for row in passport["anchors"]}
    state: dict[str, Any] = copy.deepcopy(initial_state if initial_state is not None else {})
    errors.extend(_state_errors(state, zones, anchors, "initial"))
    if errors:
        return [], errors
    result: list[dict] = []
    previous_axis: str | None = None
    for index, original in enumerate(shots, 1):
        label = f"shot {index}"
        if not isinstance(original, Mapping):
            errors.append(f"{label}: must be an object")
            continue
        shot = copy.deepcopy(dict(original))
        space = shot.get("пространство")
        if not isinstance(space, dict):
            errors.append(f"{label}: missing пространство")
            continue
        changes = space.get("changes")
        if not isinstance(changes, list):
            errors.append(f"{label}: changes must be a list")
            continue
        for change in changes:
            if not isinstance(change, Mapping) or set(change) != {"entity", "field", "from", "to", "action"}:
                errors.append(f"{label}: invalid change schema")
                continue
            entity, field = change["entity"], change["field"]
            if not _text(entity) or not isinstance(field, str) or field not in _FIELDS or not _text(change["action"]):
                errors.append(f"{label}: change needs entity, valid field and nonempty action")
                continue
            previous = state.get(entity, {}).get(field)
            if change["from"] != previous or type(change["from"]) is not type(previous):
                errors.append(f"{label} {entity}.{field}: precondition mismatch")
                continue
            if entity in anchors and field == "zone" and change["to"] != anchors[entity]["zone"]:
                errors.append(f"{label} {entity}: anchor zone cannot change")
                continue
            state.setdefault(entity, {})[field] = copy.deepcopy(change["to"])
        errors.extend(_state_errors(state, zones, anchors, label))
        if "state" in space:
            errors.extend(_state_errors(space["state"], zones, anchors, f"{label} supplied"))
            if space["state"] != state:
                errors.append(f"{label}: supplied state differs from computed state")
        camera = space.get("camera")
        if not isinstance(camera, Mapping):
            errors.append(f"{label}: camera must be an object")
        else:
            if not _text(camera.get("zone")) or camera["zone"] not in zones:
                errors.append(f"{label}: unknown camera zone")
            target = camera.get("target")
            if not _text(target) or target not in zones | anchors.keys() | state.keys():
                errors.append(f"{label}: unknown camera target")
            elif target in state and isinstance(state[target], Mapping) and state[target].get("visible") is False:
                errors.append(f"{label}: camera targets invisible entity {target}")
            if not _text(camera.get("axis_side")):
                errors.append(f"{label}: camera.axis_side must be nonempty")
            else:
                if previous_axis is not None and camera["axis_side"] != previous_axis and not _text(camera.get("transition")):
                    errors.append(f"{label}: axis_side flip requires camera.transition")
                previous_axis = camera["axis_side"]
        space["state"] = copy.deepcopy(state)
        result.append(shot)
    return result, errors


def validate_spatial_shots(shots: Any, passport: Any, initial_state: Any = None) -> list[str]:
    return _process(shots, passport, initial_state)[1]


def materialize_spatial_shots(shots: Any, passport: Any, initial_state: Any = None) -> list[dict]:
    result, errors = _process(shots, passport, initial_state)
    if errors:
        raise SpatialContractError("; ".join(errors))
    return result


def render_spatial_composition(shot: Mapping[str, Any], passport: Any) -> str:
    """Render a validated materialized instant; never replay its changes."""
    space = shot.get("пространство")
    if not isinstance(space, Mapping) or not isinstance(space.get("state"), Mapping):
        raise SpatialContractError("Render requires materialized state")
    state = space["state"]
    # Validate the final instant without applying transitions a second time.
    check = {"пространство": {"camera": space.get("camera"), "changes": [], "state": state}}
    errors = validate_spatial_shots([check], passport, state)
    if errors:
        raise SpatialContractError("; ".join(errors))
    descriptions = {r["id"]: r["description"] for r in passport["zones"] + passport["anchors"]}
    camera = space["camera"]
    target = camera["target"]
    parts = [
        f"Камера: {camera['zone']} ({descriptions[camera['zone']]}). "
        f"Направлена на {target} ({descriptions.get(target, target)}). Сторона оси: {camera['axis_side']}.",
    ]
    for entity in sorted(state):
        fields = state[entity]
        if fields.get("visible") is False:
            continue
        details = [f"зона {fields['zone']} ({descriptions[fields['zone']]})"]
        for field, title in (("facing", "обращён"), ("pose", "поза"), ("appearance", "внешность"), ("door", "дверь")):
            if field in fields:
                details.append(f"{title}: {fields[field]}")
        if "holding" in fields:
            details.append("держит: " + (", ".join(fields["holding"]) or "ничего"))
        parts.append(f"{entity}: " + "; ".join(details) + ".")
    return " ".join(parts)
