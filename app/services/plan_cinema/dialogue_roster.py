"""Recoverable omission for dialogue speakers missing from the project registry."""
from __future__ import annotations

import copy
from collections.abc import Mapping, Set
from typing import Any


def omit_unregistered_speakers(speech: dict[str, Any], registry_codes: Set[str]) -> tuple[dict[str, Any], list[str]]:
    """Keep known speakers verbatim; never transfer an unknown person's words."""
    result = copy.deepcopy(speech)
    rows = speech.get("реплики")
    if not isinstance(rows, list):
        return result, []
    kept, dropped = [], []
    for row in rows:
        if not isinstance(row, Mapping):
            kept.append(row)  # malformed transport still belongs to its normal handler
            continue
        code = row.get("кто")
        if isinstance(code, str) and code and code not in registry_codes:
            dropped.append(code)
        else:
            kept.append(copy.deepcopy(row))
    if dropped:
        result["реплики"] = kept
        speakers = {r.get("кто") for r in kept if isinstance(r, Mapping) and r.get("кто")}
        result["тип"] = "нет" if not kept else ("монолог" if len(speakers) == 1 else "диалог")
    return result, dropped
