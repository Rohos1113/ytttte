"""Pure, lossless input compaction for camera planning (not its output schema)."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

_CODE = re.compile(r"(?<!\w)c\d+(?!\w)", re.IGNORECASE)
_DEPENDENCIES = ("ref_ids", "rules", "base", "base_id", "base_code", "variant_of", "parent_id")
_CATALOG_FIELDS = ("shot_id", "крупность", "ракурс", "камера_начало")


def compact_json(value: Any) -> str:
    """Keep every value, changing JSON whitespace only."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _codes(value: Any) -> set[str]:
    if isinstance(value, str):
        return {match.group().lower() for match in _CODE.finditer(value)}
    if isinstance(value, Mapping):
        # References may be keyed by code, e.g. ref_ids={"c01": True}.
        return _codes(list(value.keys())) | _codes(list(value.values()))
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return set().union(*(_codes(item) for item in value)) if value else set()
    return set()


def scene_registry(scene: Any, shots: Any, registry: list[dict]) -> list[dict]:
    """Select scene codes and their transitive references; uncertainty keeps all.

    Scan all nested strings, including dialogue/staging, not just a cast field.
    Preserve order, full records and base/variant dependencies. Neither the
    selected list nor its nested records share mutable objects with the input.
    Unknown codes or an ambiguous registry fail open, never silently drop cast.
    """
    by_code: dict[str, dict] = {}
    for row in registry:
        ident = row.get("id") if isinstance(row, dict) else None
        if not isinstance(ident, str) or not _CODE.fullmatch(ident):
            return copy.deepcopy(registry)
        code = ident.lower()
        if code in by_code:
            return copy.deepcopy(registry)
        by_code[code] = row
    needed = _codes(scene) | _codes(shots)
    if not needed or not needed <= by_code.keys():
        return copy.deepcopy(registry)
    pending = list(needed)
    while pending:
        row = by_code[pending.pop()]
        dependencies = _codes([row.get(field) for field in _DEPENDENCIES])
        if not dependencies <= by_code.keys():
            return copy.deepcopy(registry)
        for code in dependencies - needed:
            needed.add(code)
            pending.append(code)
    return copy.deepcopy([row for row in registry if row["id"].lower() in needed])


def compact_history(accepted: Sequence[dict], extended: bool = True) -> str:
    """One full boundary plus a lossless, column-labelled earlier setup table.

    The last row is intentionally absent from the table: it is already complete.
    Earlier rows retain exactly the same setup fields as the previous catalogue,
    including every nested geometry/visibility value. No fuzzy deduplication,
    slicing of descriptions or invented camera state is permitted.
    """
    history = {
        "последняя_полная": list(accepted[-1:]),
        "каталог": {
            "поля": list(_CATALOG_FIELDS),
            "строки": [[row[field] for field in _CATALOG_FIELDS] for row in accepted[:-1]],
        },
    }
    boundary = (
        "Её конечная камера и исходящий стык обязательны для начала следующей порции. "
        if extended
        else "Её конечная камера — контекст начала следующей порции. "
    )
    return (
        "Последняя принятая постановка дана полностью; не выполняй её движение повторно. "
        + boundary
        + "Каталог содержит остальные прежние ракурсы: каждая строка соответствует полям "
        "в «поля» по порядку, вложенные значения сохранены целиком. Это данные для повторного "
        "использования точек, а не новый формат ответа. Не переделывай принятые постановки.\n"
        + compact_json(history)
    )


def build_batch_prompt(
    base_prompt: str,
    target_ids: Sequence[str],
    accepted: Sequence[dict],
    extended: bool,
) -> str:
    """Build one <=8-shot request without dropping the full scene/shot context."""
    prompt = (
        base_prompt
        + "\n\n## Техническая порция текущей сцены\n"
        + (
            "Полный список шотов выше — контекст. Верни ТОЛЬКО назначенные shot_id, "
            "по одному разу в указанном порядке; остальные шоты не возвращай. "
            "Сцену не начинай заново. Формат ответа — из основного промта.\n"
            "Назначенные shot_id: "
            + compact_json(list(target_ids))
            + "\n"
            + compact_history(accepted, extended=extended)
        )
    )
    if extended:
        prompt += (
            "\nПереход последнего назначенного шота — к следующему ID ПОЛНОГО списка, "
            "даже вне порции. Конец сцены — только последний ID списка. "
            "При непрерывном переходе предыдущей записи начни из точного конечного состояния "
            "её перехода («переход_к_следующему.конец»), а при продолжении композиции — "
            "из её конечной камеры. Не повторяй движение шота или стыка и не меняй принятую границу. "
            "Стыки внутри порции согласуй с обеими камерами."
        )
    return prompt
