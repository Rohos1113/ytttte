"""Pure ordered Logic-beat coverage for freely edited Shots.

Shot counts do not prove event coverage. Each shot instead names the source
Logic timeline beats it covers. Adjacent repeated references allow a beat to
span several shots (including reactions), without replaying an earlier beat.
This checks references, not whether the shot's prose actually depicts the beat.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def logic_coverage_problems(shots: Any, logic: Any) -> list[str]:
    """Return reference/coverage problems without modifying either input.

    Flatten ``логика_ids`` in shot order and collapse adjacent duplicates.
    That sequence must equal the source timeline's ``порядок`` sequence exactly.
    Thus adjacent beats may be merged and one beat may span adjacent shots, but
    skipped, unknown or reordered beats never become valid merely by shot count.
    Missing Logic/таймлайн is treated as an empty source timeline.
    """
    problems: list[str] = []
    if logic is None:
        timeline: Any = []
    elif not isinstance(logic, Mapping):
        return ["Покрытие Логики: логика должна быть объектом"]
    else:
        timeline = logic.get("таймлайн", [])
    if not isinstance(timeline, list):
        return ["Покрытие Логики: таймлайн должен быть списком"]

    expected: list[int] = []
    for index, beat in enumerate(timeline, 1):
        if not isinstance(beat, Mapping) or not _positive_int(beat.get("порядок")):
            problems.append(f"Покрытие Логики: таймлайн {index} должен иметь положительный целый порядок")
            continue
        ident = beat["порядок"]
        if ident in expected:
            problems.append(f"Покрытие Логики: повтор порядка {ident} в исходном таймлайне")
        expected.append(ident)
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
            problems.append(f"Шот {index}: логика_ids не должен быть пустым при наличии таймлайна")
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
            f"{compressed} не совпадает с исходным таймлайном {expected}"
        )
    return problems
