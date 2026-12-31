"""Registry identity checks and lossless, bounded spatial image prompts."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.services.plan_cinema.spatial_contract import SpatialContractError, render_spatial_composition

_CODE = re.compile(r"c\d{2,}\Z")
_VARIATION = re.compile(r"\bвариация\s+(c\d{2,})\b", re.IGNORECASE)


def _registry(registry: Sequence[Mapping[str, Any]]) -> tuple[dict, dict, list[str]]:
    people: dict[str, Mapping[str, Any]] = {}
    bases: dict[str, str] = {}
    errors: list[str] = []
    for person in registry:
        code = person.get("id")
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            continue
        if code in people:
            errors.append(f"Duplicate registry identity {code}")
        people[code] = person
    for code, person in people.items():
        name = str(person.get("имя") or person.get("name") or "")
        matches = set(_VARIATION.findall(name.lower()))
        if len(matches) > 1:
            errors.append(f"Ambiguous variation base {code}")
            continue
        base = next(iter(matches), code)
        if base not in people:
            errors.append(f"Unknown variation base {base} for {code}")
        bases[code] = base
    for code, base in bases.items():
        if base != code and bases.get(base) != base:
            errors.append(f"Variation chain/cycle is not canonical: {code}")
    return people, bases, errors


def canonical_state_problems(shots: Sequence[Mapping[str, Any]], registry: Sequence[Mapping[str, Any]]) -> list[str]:
    people, bases, errors = _registry(registry)
    for index, shot in enumerate(shots, 1):
        space = shot.get("пространство")
        state = space.get("state") if isinstance(space, Mapping) else None
        if not isinstance(state, Mapping):
            errors.append(f"shot {index}: materialized state required")
            continue
        for entity, fields in state.items():
            if not isinstance(fields, Mapping):
                errors.append(f"shot {index}: invalid state for {entity}")
                continue
            if isinstance(entity, str) and _CODE.fullmatch(entity):
                if entity not in people:
                    errors.append(f"shot {index}: unknown coded entity {entity}")
                    continue
                if bases.get(entity) != entity:
                    errors.append(f"shot {index}: {entity} must use canonical state key {bases.get(entity)}")
                appearance = fields.get("appearance", entity)
                if not isinstance(appearance, str) or appearance not in people:
                    errors.append(f"shot {index}: unknown appearance {appearance!r} for {entity}")
                elif bases.get(appearance) != bases.get(entity):
                    errors.append(f"shot {index}: appearance {appearance} belongs to another identity than {entity}")
            elif "appearance" in fields:
                errors.append(f"shot {index}: appearance requires a registered canonical character key: {entity}")
    return errors


def make_spatial_image_prompt(
    shot: Mapping[str, Any], passport: Mapping[str, Any],
    registry: Sequence[Mapping[str, Any]], limit: int = 4700,
) -> str:
    """Render all mandatory visual facts or refuse; never silently cut a person."""
    if type(limit) is not int or limit < 1:
        raise SpatialContractError("Image prompt limit must be a positive integer")
    errors = canonical_state_problems([shot], registry)
    if errors:
        raise SpatialContractError("; ".join(errors))
    people, _, _ = _registry(registry)
    parts = []
    for key, label in (("план", "План"), ("ракурс", "Ракурс"), ("высота", "Высота")):
        if shot.get(key):
            parts.append(f"{label}: {shot[key]}.")
    parts.append(render_spatial_composition(shot, passport))
    state = shot["пространство"]["state"]
    for entity in sorted(state):
        fields = state[entity]
        if fields.get("visible") is False or entity not in people:
            continue
        appearance = fields.get("appearance", entity)
        person = people[appearance]
        visual = [f"{entity}, внешность {appearance}"]
        for ru, en, label in (("имя", "name", "имя"), ("внешность", "look", "облик"), ("одежда", "clothes", "одежда")):
            value = str(person.get(ru) or person.get(en) or "").strip()
            if value:
                visual.append(f"{label}: {value}")
        parts.append("; ".join(visual) + ".")
    prompt = " ".join(parts)
    if len(prompt) > limit:
        raise SpatialContractError(f"Mandatory spatial image prompt exceeds limit: {len(prompt)} > {limit}")
    return prompt
