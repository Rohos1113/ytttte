"""Input adapters for the Shots node: current Logic units and Space cards.

The Shots node historically consumed the flat ``таймлайн`` Logic schema.  The
current Logic prompt emits ``сцены[].единицы[]``; Space emits one detailed
``пространственные_кадры`` card per unit.  These helpers keep that mapping
deterministic and leave old projects untouched.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from typing import Any

SPACE_ATTR = "пространственные_кадры"


class ShotInputError(RuntimeError):
    """The scene inputs cannot be mapped to Shots without guessing."""


def has_timeline(logic: Any) -> bool:
    if not isinstance(logic, Mapping):
        return False
    timeline = logic.get("таймлайн")
    return isinstance(timeline, list) and bool(timeline)


def scene_records(logic: Any) -> list[Mapping[str, Any]]:
    """Scene mappings from envelope, bare scene, or saved artifact payload."""
    if not isinstance(logic, Mapping):
        return []
    scenes = logic.get("сцены")
    if isinstance(scenes, list):
        return [scene for scene in scenes if isinstance(scene, Mapping)]
    if isinstance(scenes, Mapping):
        records: list[Mapping[str, Any]] = []
        for value in scenes.values():
            if not isinstance(value, Mapping):
                continue
            inner = value.get("сцены")
            if isinstance(inner, list):
                records.extend(scene for scene in inner if isinstance(scene, Mapping))
            elif "единицы" in value or "код_локации" in value:
                records.append(value)
        return records
    if "единицы" in logic or "код_локации" in logic:
        return [logic]
    return []


def logic_units(logic: Any) -> list[dict[str, Any]]:
    """Return unit mappings from the current Logic schema in source order."""
    units: list[dict[str, Any]] = []
    records = scene_records(logic)
    if records:
        for scene in records:
            rows = scene.get("единицы")
            if not isinstance(rows, list):
                continue
            units.extend(row for row in rows if isinstance(row, dict))
        return units
    if isinstance(logic, Mapping):
        rows = logic.get("единицы")
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


def declared_backgrounds(logic: Any) -> set[str]:
    """Root codes and declared child codes; empty for legacy data without them."""
    codes: set[str] = set()
    for scene in scene_records(logic):
        root = str(scene.get("код_локации") or scene.get("фон") or "").strip()
        if root:
            codes.add(root)
        children = scene.get("дочерние_фоны")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, Mapping):
                    code = str(child.get("код") or "").strip()
                    if code:
                        codes.add(code)
    return codes


def unit_backgrounds(logic: Any) -> dict[int, str]:
    """Map Logic unit order -> background code (фон_код or scene root)."""
    result: dict[int, str] = {}
    for scene in scene_records(logic):
        root = str(scene.get("код_локации") or scene.get("фон") or "").strip()
        rows = scene.get("единицы")
        if not isinstance(rows, list):
            continue
        for unit in rows:
            if not isinstance(unit, Mapping):
                continue
            order = unit.get("порядок")
            if not isinstance(order, int) or isinstance(order, bool):
                continue
            code = str(unit.get("фон_код") or "").strip() or root
            result[order] = code
    if not result and isinstance(logic, Mapping):
        rows = logic.get("единицы")
        if isinstance(rows, list):
            root = str(logic.get("код_локации") or logic.get("фон") or "").strip()
            for unit in rows:
                if not isinstance(unit, Mapping):
                    continue
                order = unit.get("порядок")
                if isinstance(order, int) and not isinstance(order, bool):
                    result[order] = str(unit.get("фон_код") or "").strip() or root
    return result


def has_background_codes(logic: Any) -> bool:
    return any(unit_backgrounds(logic).values()) or bool(declared_backgrounds(logic))


def assign_shot_backgrounds(
    kadry: Sequence[Any], logic: Any, *, fallback: str = ""
) -> list[Any]:
    """Derive each shot's фон_код from covered Logic units; never from the model.

    Ambiguous shots (units from two backgrounds) are left without a single code
    so ``shot_background_problems`` rejects them instead of silently picking one.
    Legacy Logic without background codes keeps the old scene fallback untouched.
    """
    mapping = unit_backgrounds(logic)
    if not any(mapping.values()):
        if not fallback:
            return list(kadry) if not isinstance(kadry, list) else kadry
        for row in kadry:
            if isinstance(row, dict) and not str(row.get("фон_код") or "").strip():
                row["фон_код"] = fallback
        return list(kadry)
    for row in kadry:
        if not isinstance(row, dict):
            continue
        refs = row.get("логика_ids")
        codes: list[str] = []
        if isinstance(refs, list):
            for ref in refs:
                if isinstance(ref, int) and not isinstance(ref, bool):
                    code = mapping.get(ref)
                    if code and code not in codes:
                        codes.append(code)
        if len(codes) == 1:
            row["фон_код"] = codes[0]
        elif not codes:
            row["фон_код"] = str(row.get("фон_код") or "").strip() or fallback
        # len(codes) > 1: leave as is; validation reports the mixed-background shot.
    return list(kadry)


def shot_background_problems(shots: Any, logic: Any) -> list[str]:
    """One shot carries exactly one фон_код; it must match covered Logic units."""
    if not isinstance(shots, (list, tuple)):
        return []
    mapping = unit_backgrounds(logic)
    declared = declared_backgrounds(logic)
    if not any(mapping.values()) and not declared:
        return []
    problems: list[str] = []
    for index, shot in enumerate(shots, 1):
        if not isinstance(shot, Mapping):
            continue
        label = str(shot.get("id") or f"шот {index}")
        refs = shot.get("логика_ids")
        codes: list[str] = []
        if isinstance(refs, list):
            for ref in refs:
                if isinstance(ref, int) and not isinstance(ref, bool) and ref in mapping:
                    code = mapping[ref]
                    if code and code not in codes:
                        codes.append(code)
        row_code = str(shot.get("фон_код") or "").strip()
        if len(codes) > 1:
            problems.append(
                f"{label}: шот объединяет звенья с разными фонами {codes} — "
                "разрежь шот на границе смены фона"
            )
            continue
        if len(codes) == 1:
            expected = codes[0]
            if declared and expected not in declared:
                problems.append(
                    f"{label}: фон_код {expected!r} не объявлен в сцене Логики"
                )
            if not row_code:
                problems.append(
                    f"{label}: нет фон_код (по покрываемым звеньям ожидался {expected!r})"
                )
            elif row_code != expected:
                problems.append(
                    f"{label}: фон_код {row_code!r} не совпадает с фоном покрываемых "
                    f"звеньев Логики {expected!r}"
                )
        elif row_code and declared and row_code not in declared:
            problems.append(f"{label}: фон_код {row_code!r} не объявлен в сцене Логики")
    return problems


def is_units_logic(logic: Any) -> bool:
    return not has_timeline(logic) and bool(logic_units(logic))


def logic_beats(logic: Any) -> list[dict[str, Any]]:
    """Beats used by batching and coverage: old timeline first, then new units."""
    if not isinstance(logic, Mapping):
        return []
    timeline = logic.get("таймлайн")
    if isinstance(timeline, list) and timeline:
        return [row for row in timeline if isinstance(row, dict)]
    return logic_units(logic)


def _speech_text(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def prepare_shots_logic(logic: Any, speech: Any) -> dict[str, Any]:
    """Copy new-format Logic and attach each used replica to its source line.

    Unused speech lines are ignored and never block the node.  Shots keeps the
    old ``реплика`` link used by batching and validation; it is added to a copy,
    stored Logic is never mutated.
    """
    if not is_units_logic(logic):
        return logic  # type: ignore[return-value]
    prepared = copy.deepcopy(dict(logic))
    lines = speech.get("реплики") if isinstance(speech, Mapping) else None
    if not isinstance(lines, list):
        lines = []
    cursor = 1
    for unit in logic_units(prepared):
        words = unit.get("слова")
        if words is None:
            unit["реплика"] = None
            continue
        match = None
        if isinstance(words, Mapping):
            wanted = _speech_text(words.get("текст"))
            for index in range(cursor, len(lines) + 1):
                line = lines[index - 1]
                if isinstance(line, Mapping) and _speech_text(line.get("текст")) == wanted:
                    match = index
                    break
        if match is None:
            match = cursor if cursor <= len(lines) else None
        unit["реплика"] = match
        if match is not None:
            cursor = match + 1
    return prepared


def batch_logic(logic: Any, beats: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return a copy of new-format Logic narrowed to the batch units."""
    if not is_units_logic(logic):
        return logic  # type: ignore[return-value]
    orders = {beat.get("порядок") for beat in beats if isinstance(beat, Mapping)}
    result = copy.deepcopy(dict(logic))
    # attrs["логика_сцены"] у ноды-приёма: единицы верхним уровнем, без списка
    # сцен. Без этой ветки batch_logic возвращал всю сцену, и LLM для пачки
    # [1, 2] получал все звенья [1..5] — coverage падал.
    top_units = result.get("единицы")
    if isinstance(top_units, list):
        result["единицы"] = [
            row for row in top_units
            if isinstance(row, dict) and row.get("порядок") in orders
        ]
        bits = result.get("биты")
        if isinstance(bits, list):
            kept_bits = [bit for bit in bits if isinstance(bit, dict) and bit.get("бит") in {
                row.get("бит") for row in result["единицы"] if isinstance(row, dict)
            }]
            if kept_bits:
                result["биты"] = kept_bits
    scenes = result.get("сцены")
    if isinstance(scenes, list):
        kept_scenes: list[Any] = []
        for scene in scenes:
            if not isinstance(scene, dict):
                continue
            rows = scene.get("единицы")
            if isinstance(rows, list):
                scene["единицы"] = [
                    row
                    for row in rows
                    if isinstance(row, dict) and row.get("порядок") in orders
                ]
            bits = scene.get("биты")
            if isinstance(bits, list):
                kept_bits: list[Any] = []
                for bit in bits:
                    if not isinstance(bit, dict):
                        continue
                    bit_units = bit.get("единицы")
                    if isinstance(bit_units, list):
                        selected = [value for value in bit_units if value in orders]
                        if not selected:
                            continue
                        bit["единицы"] = selected
                    kept_bits.append(bit)
                scene["биты"] = kept_bits
            if scene.get("единицы"):
                kept_scenes.append(scene)
        result["сцены"] = kept_scenes
    return result


def _space_rows(space: Any) -> list[Mapping[str, Any]]:
    if not isinstance(space, Sequence) or isinstance(space, (str, bytes)):
        return []
    return [row for row in space if isinstance(row, Mapping)]


def _space_by_order(space: Any) -> dict[int, Mapping[str, Any]]:
    """Index available cards by order; duplicates use the first card."""
    by_order: dict[int, Mapping[str, Any]] = {}
    for row in _space_rows(space):
        order = row.get("логика_порядок")
        if isinstance(order, int) and not isinstance(order, bool) and order not in by_order:
            by_order[order] = row
    return by_order


def space_cards_for_scene(space: Any, logic: Any) -> list[dict[str, Any]]:
    """Best-effort cards for the Logic units, in unit order.

    Missing cards are simply omitted; extra cards are ignored.  The node may
    still use Logic's own ``до``/``после`` for units without a card.
    """
    by_order = _space_by_order(space)
    cards: list[dict[str, Any]] = []
    for unit in logic_units(logic):
        order = unit.get("порядок")
        card = by_order.get(order) if isinstance(order, int) and not isinstance(order, bool) else None
        if card is not None:
            cards.append(copy.deepcopy(dict(card)))
    return cards


def _variant_bases(registry: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Variant code -> base code, only for cards with an explicit ``правила``."""
    result: dict[str, str] = {}
    for card in registry:
        if not isinstance(card, Mapping):
            continue
        code = str(card.get("id") or card.get("код") or "").strip()
        base = str(card.get("правила") or card.get("rules") or "").strip()
        if code and base and re.fullmatch(r"c\d{2,}", code) and re.fullmatch(r"c\d{2,}", base):
            result[code] = base
    return result


def _camera_codes(shot: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    camera = shot.get("съемка")
    if isinstance(camera, Mapping):
        for side in ("начало", "конец"):
            endpoint = camera.get(side)
            if not isinstance(endpoint, Mapping):
                continue
            for row in endpoint.get("видимые") or []:
                if isinstance(row, Mapping):
                    code = str(row.get("код") or "").strip()
                    if code:
                        out.add(code)
    for field in ("кто_где", "позы"):
        out.update(re.findall(r"\bc\d{2,}\b", str(shot.get(field) or "")))
    return out


def add_variant_appearances(
    shots: Sequence[Mapping[str, Any]],
    registry: Sequence[Mapping[str, Any]],
    logic: Mapping[str, Any],
    space: Any,
) -> list[dict[str, Any]]:
    """Materialize base -> active-variant ``appearance`` on Shot endpoints.

    The Shots contract keeps the canonical base code in prose and camera
    visibility, while the active visual state is the ``appearance`` field in
    ``пространство``.  Space cards may already carry the variant as the
    character key; this adapter translates those facts for the understood
    Shots contract.  It never overwrites an explicit non-base appearance and
    never invents a variant if the corresponding Space card does not use it.
    """
    variant_base = _variant_bases(registry)
    if not variant_base:
        return [copy.deepcopy(dict(shot)) for shot in shots]
    order_variants: dict[int, dict[str, set[str]]] = {}
    for card in space or []:
        if not isinstance(card, Mapping):
            continue
        order = card.get("логика_порядок") or card.get("порядок")
        if not isinstance(order, int) or isinstance(order, bool):
            continue
        for side in ("до", "после"):
            section = card.get(side)
            if not isinstance(section, Mapping):
                continue
            for person in section.get("персонажи") or []:
                if not isinstance(person, Mapping):
                    continue
                code = str(person.get("код") or "").strip()
                base = variant_base.get(code)
                if base:
                    order_variants.setdefault(order, {}).setdefault(base, set()).add(code)
    if not order_variants:
        return [copy.deepcopy(dict(shot)) for shot in shots]
    updated: list[dict[str, Any]] = []
    for raw_shot in shots:
        if not isinstance(raw_shot, Mapping):
            continue
        shot = copy.deepcopy(dict(raw_shot))
        orders = [
            int(order)
            for order in (shot.get("логика_ids") or [])
            if isinstance(order, int) and not isinstance(order, bool)
        ]
        if not orders:
            updated.append(shot)
            continue
        candidates: dict[str, set[str]] = {}
        first_variant: dict[str, str] = {}
        for order in sorted(orders):
            for base, variants in order_variants.get(order, {}).items():
                candidates.setdefault(base, set()).update(variants)
                if base not in first_variant:
                    first_variant[base] = sorted(variants)[0]
        used = _camera_codes(shot)
        if not isinstance(shot.get("пространство"), Mapping):
            shot["пространство"] = {"initial": {}, "changes": []}
        space_block = shot["пространство"]
        if not isinstance(space_block.get("initial"), dict):
            space_block["initial"] = {}
        initial = space_block["initial"]
        for base, variants in candidates.items():
            if base not in used or not variants:
                continue
            variant = first_variant.get(base) or sorted(variants)[0]
            state = initial.get(base)
            if isinstance(state, dict):
                current = str(state.get("appearance") or "").strip()
                if current and current != base:
                    continue
                if current != variant:
                    state["appearance"] = variant
            else:
                state = {"appearance": variant}
                camera = shot.get("съемка")
                visible = False
                if isinstance(camera, Mapping):
                    for side in ("начало", "конец"):
                        endpoint = camera.get(side)
                        if isinstance(endpoint, Mapping) and any(
                            isinstance(row, Mapping) and str(row.get("код") or "") == base
                            for row in endpoint.get("видимые") or []
                        ):
                            visible = True
                            break
                if visible:
                    state["visible"] = True
                initial[base] = state
        updated.append(shot)
    return updated


def space_cards_for_batch(
    space: Any, beats: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Best-effort Space cards for the units of one model batch."""
    by_order = _space_by_order(space)
    cards: list[dict[str, Any]] = []
    for unit in beats:
        if not isinstance(unit, Mapping):
            continue
        order = unit.get("порядок")
        card = by_order.get(order) if isinstance(order, int) and not isinstance(order, bool) else None
        if card is not None:
            cards.append(copy.deepcopy(dict(card)))
    return cards
