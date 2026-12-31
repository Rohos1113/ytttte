"""Insert exact source replicas by reference, without judging scene coverage."""
from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any


def insert_source_dialogue(row: Mapping[str, Any], speech: Mapping[str, Any]) -> dict[str, Any]:
    """Return an independent row; plural references take precedence over legacy.

    References are one-based, strictly increasing integers. This validates
    reference syntax only, not coverage, dialogue meaning or shot quality.
    """
    result = copy.deepcopy(dict(row))
    if "реплики_ids" in row:
        references = row["реплики_ids"]
        if not isinstance(references, list):
            raise RuntimeError("реплики_ids должен быть списком целых номеров")
    else:
        legacy = row.get("реплика_id")
        references = [] if legacy is None else [legacy]
    source = speech.get("реплики") or []
    if not isinstance(source, list):
        raise RuntimeError("Исходные реплики должны быть списком")
    previous = 0
    replicas = []
    for reference in references:
        if type(reference) is not int or not 1 <= reference <= len(source):
            raise RuntimeError(f"Некорректный номер исходной реплики: {reference!r}")
        if reference <= previous:
            raise RuntimeError("Номера реплик внутри шота должны быть уникальны и идти по порядку")
        original = source[reference - 1]
        if not isinstance(original, Mapping) or "кто" not in original or "текст" not in original:
            raise RuntimeError(f"Некорректная исходная реплика: {reference}")
        replicas.append(copy.deepcopy(dict(original)))
        previous = reference
    result["реплики_ids"] = copy.deepcopy(references)
    result["реплики"] = replicas
    for alias in ("говорит", "реплика", "реплика_id"):
        result.pop(alias, None)
    return result


def dialogue_rows(shot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Read canonical plural dialogue first; singleton fields are legacy input only.

    Invalid plural shapes raise rather than falling back to stale aliases.
    Callers decide whether malformed input is a validation error or no QC exemption.
    """
    if "реплики" in shot:
        replicas = shot["реплики"]
        if not isinstance(replicas, list) or any(not isinstance(row, Mapping) for row in replicas):
            raise ValueError("реплики должны быть списком объектов")
        return list(replicas)
    who, text = shot.get("говорит", ""), shot.get("реплика", "")
    if who == "" and text == "":
        return []
    return [{"кто": who, "текст": text}]
