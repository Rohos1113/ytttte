"""Explicit single-node scene scope; never infer a partial project from stale data."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

SCOPE_KEY = "plan_cinema_scene_scope"


def validate_scene_numbers(numbers: Any) -> list[int]:
    if (not isinstance(numbers, list) or not numbers
            or any(type(number) is not int or number < 1 for number in numbers)
            or len(numbers) != len(set(numbers))):
        raise ValueError("Нужен непустой список уникальных положительных номеров сцен")
    return sorted(numbers)


def selected_scene_numbers(project: Any, node_key: str | None = None) -> list[int] | None:
    scope = (getattr(project, "meta", None) or {}).get(SCOPE_KEY)
    if scope is None:
        return None
    if not isinstance(scope, dict) or not str(scope.get("node_key") or "").strip():
        raise ValueError("Некорректная область запуска ноды")
    if node_key is not None and scope["node_key"] != node_key:
        return None
    return validate_scene_numbers(scope.get("scene_numbers"))


def select_scenes(frames: Sequence[Any], numbers: list[int] | None) -> list[Any]:
    if numbers is None:
        return list(frames)
    required = validate_scene_numbers(numbers)
    selected = [frame for frame in frames if int(frame.number) in required]
    found = [int(frame.number) for frame in selected]
    if sorted(found) != required:
        raise ValueError("Выбранные сцены отсутствуют или повторяются в проекте")
    return selected
