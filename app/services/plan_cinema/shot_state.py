"""Sparse persisted spatial facts; materialized state exists only in returned copies."""
from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

FIELDS = frozenset({"zone", "facing", "pose", "holding", "visible", "appearance", "door"})
_CHANGE = {"entity", "field", "from", "to", "action"}


def _validate_state(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"shot state: {label} must be an object")
    result = copy.deepcopy(dict(value))
    for entity, fields in result.items():
        if not isinstance(entity, str) or not entity.strip() or not isinstance(fields, Mapping) or not fields or set(fields) - FIELDS:
            raise ValueError(f"shot state: {label} invalid entity/fields")
        for field, item in fields.items():
            if field == "holding":
                valid = isinstance(item, list) and all(isinstance(code, str) and code.strip() for code in item)
            elif field == "visible":
                valid = type(item) is bool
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
    for index, source in enumerate(shots):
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
            _validate_state({entity: {field: change["to"]}}, "change target")
            if change["from"] is None:
                # Legacy synthetic initialisation has no causal event. Convert it
                # to a fact declaration, never retain its made-up action label.
                if field in current.get(entity, {}):
                    if current[entity][field] == change["to"]:
                        continue
                    raise ValueError(f"shot state: null initialisation overwrites known {entity}.{field}")
                if field in initial.get(entity, {}) and initial[entity][field] != change["to"]:
                    raise ValueError("shot state: conflicting initial facts")
                initial.setdefault(entity, {})[field] = copy.deepcopy(change["to"])
                continue
            if change["from"] == change["to"]:
                raise ValueError("shot state: no-op change is not an actual transition")
            if not isinstance(change["action"], str) or not change["action"].strip():
                raise ValueError("shot state: actual transition needs an action")
            normalized.append(copy.deepcopy(dict(change)))
        # A legacy first full state is the existing baseline, not an invented
        # action. Later legacy states are verification only, never authorities.
        if index == 0 and declared is not None and not current and not initial and not normalized:
            initial = copy.deepcopy(declared)
        for entity, fields in initial.items():
            for field, value in fields.items():
                if field in current.get(entity, {}):
                    raise ValueError(f"shot state: repeated initial fact {entity}.{field}")
                current.setdefault(entity, {})[field] = copy.deepcopy(value)
        for change in normalized:
            entity, field = change["entity"], change["field"]
            if field not in current.get(entity, {}) or current[entity][field] != change["from"]:
                raise ValueError(f"shot state: precondition mismatch {entity}.{field}")
            current[entity][field] = copy.deepcopy(change["to"])
        if declared is not None and declared != current:
            raise ValueError("shot state: legacy state differs from verified initial/changes")
        space.update(initial=initial, changes=normalized, state=copy.deepcopy(current))
        shot["пространство"] = space
        result.append(shot)
    return result


def sparse_shot_problems(shots: Any) -> list[str]:
    """Strict fresh/checkpoint wire shape; legacy migration is a separate API.

    This checks the response itself, not scene continuity (which may depend on
    an external initial state). ``hydrate_shots`` verifies those preconditions.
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
        seen: set[tuple[str, str]] = set()
        for change in changes:
            if not isinstance(change, Mapping) or set(change) != _CHANGE:
                problems.append(f"{label}: invalid actual change fields")
                continue
            entity, field = change["entity"], change["field"]
            if not isinstance(entity, str) or not entity.strip() or not isinstance(field, str) or field not in FIELDS:
                problems.append(f"{label}: invalid actual change entity/field")
                continue
            identity = (entity, field)
            if identity in seen:
                problems.append(f"{label}: duplicate transition for {entity}.{field} in one START")
            seen.add(identity)
            if change["from"] is None:
                problems.append(f"{label}: from null is initialisation, not an actual transition")
            elif change["from"] == change["to"]:
                problems.append(f"{label}: no-op transition forbidden")
            else:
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
    """Return runtime copies with verified START state; never mutate stored cards."""
    return _prepare(shots, initial_state)


def compact_shots(
    shots: Sequence[Mapping[str, Any]], initial_state: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Verify first, migrate legacy null-init facts, then remove all state copies."""
    rows = _prepare(shots, initial_state)
    for row in rows:
        row["пространство"].pop("state", None)
    return rows
