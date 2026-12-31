"""Same-scene previous-frame references for assembled image prompts.

The chain is deterministic from the current scene order and the side of the
location each phase uses. Prompt text and reference attachment must use the
same entry; a mismatch is a stale prompt, never a silent fallback.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.plan_cinema.location_prompt_view import _direction, location_view_side

PHASE_NAMES = {"start": "START", "end": "END"}
# A frame may reference the nearest previous frame of the same scene when the
# camera is on the same axis: the same side (0°) or the opposite side (180°).
_AXIS = {
    "north": "north-south",
    "south": "north-south",
    "east": "east-west",
    "west": "east-west",
    "northeast": "northeast-southwest",
    "southwest": "northeast-southwest",
    "northwest": "northwest-southeast",
    "southeast": "northwest-southeast",
}


def _axis(side: str | None) -> str | None:
    return _AXIS.get(side) if side else None


def reference_name(shot_id: str, phase: str, pair: bool) -> str:
    """Human reference name used by prompt notes and attachment labels."""
    if pair:
        return f"{shot_id} {PHASE_NAMES[phase]}"
    return shot_id


def _camera(state: Mapping[str, Any]) -> Mapping[str, Any]:
    data = state.get("shot_data")
    if not isinstance(data, Mapping):
        return {}
    camera = data.get("камера")
    if isinstance(camera, Mapping) and camera:
        return camera
    source = data.get("source_context")
    if isinstance(source, Mapping) and isinstance(source.get("камера"), Mapping):
        return source["камера"]
    return {}


def _raw_camera(card: Mapping[str, Any], phase: str) -> Mapping[str, Any]:
    filming = card.get("съемка")
    if not isinstance(filming, Mapping):
        return {}
    raw = filming.get("начало" if phase == "start" else "конец")
    return raw if isinstance(raw, Mapping) else {}


def phase_side(card: Mapping[str, Any], phase: str) -> str | None:
    """Side of the location used by one phase (north/south/east/west)."""
    contract = card.get("image_prompt")
    state = contract.get(phase) if isinstance(contract, Mapping) else None
    camera = _camera(state) if isinstance(state, Mapping) else {}
    location = state.get("location") if isinstance(state, Mapping) else None
    if isinstance(location, Mapping) and camera:
        side = location_view_side(location, camera)
        if side is not None:
            return side
    raw = camera or _raw_camera(card, phase)
    if raw:
        # Without an admitted two-view mapping, keep an explicit cardinal
        # direction; an oblique direction with no mapping stays unknown.
        return _direction(str(raw.get("направление") or raw.get("цель") or "").strip())
    return None


def build_scene_chain(cards: list[Mapping[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Return reference-chain entries for every active phase in one scene.

    Only active cards participate, in scene order: START precedes END. The
    nearest prior phase on the same camera axis is the previous reference:
    same side (0°) or opposite side (180°). For END that matches its own START
    on the same side, the special START-background lock is set. Missing sides
    are not guessed and different axes (e.g. north vs east) never select a
    reference. An opposite-side match is marked ``relation: "opposite"`` so
    prompts can forbid copying the reversed background.
    """
    history: list[dict[str, Any]] = []
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for card in cards:
        if not isinstance(card, Mapping) or card.get("активен") is False:
            continue
        shot_id = str(card.get("id") or "").strip()
        if not shot_id:
            continue
        contract = card.get("image_prompt")
        pair = isinstance(contract, Mapping) and isinstance(contract.get("end"), Mapping)
        phases = ["start"] + (["end"] if pair else [])
        start_side = phase_side(card, "start") if pair else None
        for phase in phases:
            side = phase_side(card, phase)
            axis = _axis(side)
            previous: dict[str, Any] | None = None
            if axis is not None:
                for item in reversed(history):
                    if item["axis"] == axis:
                        previous = item
                        break
            start_fixed = bool(phase == "end" and side is not None and start_side == side)
            if start_fixed:
                own_start = next(
                    (item for item in reversed(history)
                     if item["shot_id"] == shot_id and item["phase"] == "start"),
                    None,
                )
                if own_start is None:
                    start_fixed = False
                else:
                    # END's START is immediately before it, so it is also the
                    # nearest previous same-side reference.
                    previous = own_start if own_start["side"] == side else previous
                    if previous is not own_start:
                        start_fixed = False
            entry = {
                "side": side,
                "start_fixed": start_fixed,
                "previous": (
                    {
                        "name": previous["name"],
                        "shot_id": previous["shot_id"],
                        "phase": previous["phase"],
                    }
                    if previous is not None else None
                ),
            }
            if previous is not None and previous["side"] != side:
                entry["relation"] = "opposite"
            result[(shot_id, phase)] = entry
            history.append({
                "name": reference_name(shot_id, phase, pair),
                "shot_id": shot_id,
                "phase": phase,
                "side": side,
                "axis": _axis(side),
            })
    return result


def chain_entry(card: Mapping[str, Any], phase: str) -> dict[str, Any] | None:
    contract = card.get("image_prompt")
    state = contract.get(phase) if isinstance(contract, Mapping) else None
    data = state.get("shot_data") if isinstance(state, Mapping) else None
    entry = data.get("reference_chain") if isinstance(data, Mapping) else None
    return entry if isinstance(entry, dict) else None


def previous_name(card: Mapping[str, Any], phase: str) -> str | None:
    entry = chain_entry(card, phase)
    previous = entry.get("previous") if entry else None
    name = previous.get("name") if isinstance(previous, Mapping) else None
    return name if isinstance(name, str) and name.strip() else None
