"""Pure ordered Logic-beat coverage for freely edited Shots.

Shot counts do not prove event coverage. Each shot instead names the source
Logic beats it covers. Adjacent repeated references allow a beat to span
several shots (including reactions), without replaying an earlier beat.
This checks references, not whether the shot's prose actually depicts the beat.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _expected_orders(logic: Any) -> tuple[list[int], list[str]]:
    """Read either the legacy timeline or the current units schema."""
    if logic is None:
        return [], []
    if not isinstance(logic, Mapping):
        return [], ["Покрытие Логики: логика должна быть объектом"]

    if "таймлайн" in logic:
        timeline = logic.get("таймлайн")
        if not isinstance(timeline, list):
            return [], ["Покрытие Логики: таймлайн должен быть списком"]
        expected: list[int] = []
        problems: list[str] = []
        for index, beat in enumerate(timeline, 1):
            if not isinstance(beat, Mapping) or not _positive_int(beat.get("порядок")):
                problems.append(
                    f"Покрытие Логики: таймлайн {index} должен иметь положительный целый порядок"
                )
                continue
            ident = beat["порядок"]
            if ident in expected:
                problems.append(f"Покрытие Логики: повтор порядка {ident} в исходном таймлайне")
            expected.append(ident)
        return expected, problems

    if "сцены" in logic:
        scenes = logic.get("сцены")
        if not isinstance(scenes, list):
            return [], ["Покрытие Логики: сцены должны быть списком"]
        units: list[Mapping[str, Any]] = []
        problems = []
        for scene_index, scene in enumerate(scenes, 1):
            if not isinstance(scene, Mapping):
                problems.append(f"Покрытие Логики: сцена {scene_index} должна быть объектом")
                continue
            rows = scene.get("единицы")
            if not isinstance(rows, list):
                problems.append(
                    f"Покрытие Логики: сцена {scene_index} — единицы должны быть списком"
                )
                continue
            for unit_index, unit in enumerate(rows, 1):
                if not isinstance(unit, Mapping):
                    problems.append(
                        f"Покрытие Логики: единица {scene_index}.{unit_index} должна быть объектом"
                    )
                    continue
                units.append(unit)
        return _units_orders(units)

    if "единицы" in logic:
        # Логика одной сцены (attrs["логика_сцены"] у ноды-приёма): это тот же
        # формат ``сцены[].единицы[]``, только без внешнего списка сцен.
        # Без этой ветки coverage считал набор звеньев пустым и отвергал шоты
        # с «неизвестный порядок Логики 1».
        rows = logic.get("единицы")
        if not isinstance(rows, list):
            return [], ["Покрытие Логики: единицы должны быть списком"]
        units = []
        problems = []
        for unit_index, unit in enumerate(rows, 1):
            if not isinstance(unit, Mapping):
                problems.append(
                    f"Покрытие Логики: единица {unit_index} должна быть объектом"
                )
                continue
            units.append(unit)
        expected, unit_problems = _units_orders(units)
        return expected, problems + unit_problems

    return [], []


def _units_orders(units: list[Mapping[str, Any]]) -> tuple[list[int], list[str]]:
    """Порядки единиц Логики: положительные, уникальные, в порядке списка."""
    problems: list[str] = []
    expected: list[int] = []
    for index, unit in enumerate(units, 1):
        order = unit.get("порядок")
        if not _positive_int(order):
            problems.append(
                f"Покрытие Логики: единица {index} должна иметь положительный целый порядок"
            )
            continue
        assert isinstance(order, int)
        if order in expected:
            problems.append(f"Покрытие Логики: повтор порядка {order} в единицах Логики")
        expected.append(order)
    return expected, problems


def logic_coverage_problems(shots: Any, logic: Any) -> list[str]:
    """Return reference/coverage problems without modifying either input.

    Flatten ``логика_ids`` in shot order and collapse adjacent duplicates.
    That sequence must equal the source beats' ``порядок`` sequence exactly.
    Thus adjacent beats may be merged and one beat may span adjacent shots, but
    skipped, unknown or reordered beats never become valid merely by shot count.
    Both the legacy ``таймлайн`` and the current ``сцены[].единицы[]`` schema
    are accepted; missing Logic is treated as an empty source.
    """
    expected, problems = _expected_orders(logic)
    if problems:
        return problems
    if not isinstance(shots, list):
        return ["Покрытие Логики: шоты должны быть списком"]

    known = set(expected)
    compressed: list[int] = []
    for index, shot in enumerate(shots, 1):
        if not isinstance(shot, Mapping):
            problems.append(f"Шот {index}: шот должен быть объектом")
            continue
        refs = shot.get("логика_ids")
        if not isinstance(refs, list):
            problems.append(f"Шот {index}: логика_ids должен быть списком")
            continue
        if expected and not refs:
            problems.append(f"Шот {index}: логика_ids не должен быть пустым при наличии звеньев Логики")
        for ref in refs:
            if not _positive_int(ref):
                problems.append(f"Шот {index}: логика_ids содержит не положительное целое число")
                continue
            if ref not in known:
                problems.append(f"Шот {index}: неизвестный порядок Логики {ref}")
                continue
            if not compressed or compressed[-1] != ref:
                compressed.append(ref)
    if compressed != expected:
        problems.append(
            "Покрытие Логики: порядок ссылок после сжатия соседних повторов "
            f"{compressed} не совпадает с исходными звеньями Логики {expected}"
        )
    return problems
