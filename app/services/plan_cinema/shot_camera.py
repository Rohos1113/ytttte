"""Deterministic camera compatibility view of the current Shots filming blocks.

There is exactly one directing source: ``кадры[*].съемка``. Stored old camera
plans, prompts, model checkpoints and downstream image text are never fallbacks.
"""
from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from app.services.plan_cinema.shot_filming import filming_problems

SOURCE = "shots.съемка"
# All raw shot inputs used by cinematography/rendering; never include compiled
# prompts, background bindings, generation status or this compatibility cache.
_SOURCE_FIELDS = (
    "id", "номер", "порядок", "активен", "действие", "кто", "где", "кто_где", "позы", "эмоции",
    "реплики", "говорит", "реплика", "реплики_ids", "реплика_id", "предметы",
    "сцена", "место", "пространство", "съемка", "source_shot_ids", "event_refs", "dialogue_refs", "anchor",
)
_RERUN = "Камера: нужна полная съемка текущих кадров; перезапустите Шоты"


def _endpoint(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "положение": value["точка"], "высота": value["высота"], "цель": value["направление"],
        "крупность": value["план"], "ракурс": copy.deepcopy(value["ракурс"]), "фокус": value["фокус"],
        "видимые_персонажи": [
            {"код": person["код"], "видимость": person["часть_тела"], "положение": person["место_в_изображении"]}
            for person in value["видимые"]
        ],
        # No verified source field describes environment framing. Do not invent
        # landmarks or turn optical focus into a purported spatial description.
        "видимое_пространство": "",
    }


def camera_plan_from_shots(
    shots: Sequence[Mapping[str, Any]], registry: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Validate every source row before returning an isolated camera projection.

    Endpoint-specific size/angle/focus remain authoritative; the top-level pair
    is START-only compatibility. Movement/transition prose is not parsed into
    invented trajectories, tempo or physical endpoints. This is deliberately
    not the old exact-field camera response schema.
    """
    issues = filming_problems(shots, registry, validate_character_codes=False)
    if issues:
        raise ValueError(_RERUN + ": " + "; ".join(issues))
    raw = [{key: copy.deepcopy(shot[key]) for key in _SOURCE_FIELDS if key in shot} for shot in shots]
    source = json.dumps({"source": SOURCE, "version": 1, "кадры": raw}, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    key = hashlib.sha256(source.encode("utf-8")).hexdigest()
    rows = []
    for shot in shots:
        filming = shot["съемка"]
        link = filming["стык"]
        rows.append({
            "shot_id": shot["id"], "крупность": filming["начало"]["план"],
            "ракурс": copy.deepcopy(filming["начало"]["ракурс"]),
            "камера_начало": _endpoint(filming["начало"]),
            "камера_конец": _endpoint(filming["конец"]) if filming.get("точность") != "одна картинка" else None,
            "движение": {"тип": filming["движение"], "задача": filming["задача"], "темп": "",
                         "начало": "", "траектория": "", "окончание": ""},
            "переход_к_следующему": {"shot_id": link["следующий"], "тип": link["тип"],
                                     "приём": "нет", "обоснование": link["причина"], "начало": "", "конец": ""},
        })
    return {"source_key": key, "source": SOURCE, "шоты": rows}


def camera_plan_from_attrs(
    attrs: Mapping[str, Any], registry: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Use only current nested Shots; never reuse ``постановка_камеры``."""
    if not isinstance(attrs, Mapping):
        raise ValueError(_RERUN)
    shots = attrs.get("кадры")
    if not isinstance(shots, list):
        raise ValueError(_RERUN)
    return camera_plan_from_shots(shots, registry)
