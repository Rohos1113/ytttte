"""Resumable compact location mapping followed by bounded per-location planning."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.services.plan_cinema.spatial_planning import load_spatial_plan, plan_problems, render_location_prompt


def _key(source: Any) -> str:
    return hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _mapping_errors(mapping: Any, required: set[str]) -> list[str]:
    if not isinstance(mapping, dict) or set(mapping) != {"scenes"} or not isinstance(mapping["scenes"], dict):
        return ["Нужен ровно объект scenes с привязками номер:location_id"]
    if set(mapping["scenes"]) != required:
        return ["Нужны точные уникальные номера всех исходных сцен"]
    if any(not isinstance(loc, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", loc) for loc in mapping["scenes"].values()):
        return ["location_id должен быть стабильным ASCII идентификатором"]
    return []


async def load_batched_spatial_plan(
    path: Path, scenes: Sequence[Mapping[str, Any]], registry: Sequence[Mapping[str, Any]],
    ask_json: Callable[[str], Awaitable[Any]],
    *, mapping_prompt: str | None = None, passport_prompt: str | None = None,
) -> dict[str, Any]:
    """Keep the existing final-plan format; resume frozen fragments on failure."""
    path = Path(path)
    if path.exists():
        return await load_spatial_plan(path, scenes, registry, ask_json, **({"master_prompt": passport_prompt} if passport_prompt is not None else {}))
    if not scenes or any(type(scene.get("номер")) is not int or scene["номер"] < 1 for scene in scenes):
        raise RuntimeError("Нужны непустые сцены с положительными целыми номерами")
    required = {str(scene["номер"]) for scene in scenes}
    if len(required) != len(scenes):
        raise RuntimeError("Номера исходных сцен должны быть уникальны")
    source = {"version": 1, "scenes": list(scenes), "registry": list(registry)}
    source_key = _key(source)
    folder = path.parent / f"{path.stem}-parts"
    folder.mkdir(parents=True, exist_ok=True)
    map_path = folder / "location-map.json"
    if map_path.exists():
        saved = json.loads(map_path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or saved.get("source_key") != source_key:
            raise RuntimeError("Источники карты локаций изменились или кэш повреждён")
        mapping: Any = saved.get("mapping")
        issues = _mapping_errors(mapping, required)
        if issues:
            raise RuntimeError("Повреждена сохранённая карта локаций: " + str(issues))
    else:
        compact = [{"номер": scene["номер"], "место": scene.get("место", "")} for scene in scenes]
        template = mapping_prompt if mapping_prompt is not None else (
            Path(__file__).resolve().parents[3] / "templates" / "node_groups" / "plan_cinema" / "locations_map_ru.md"
        ).read_text(encoding="utf-8")
        prompt = render_location_prompt(template, compact)
        mapping = None
        issues = []
        for _ in range(2):
            correction = "" if mapping is None else "\nИсправь: " + json.dumps({"previous": mapping, "problems": issues}, ensure_ascii=False)
            mapping = await ask_json(prompt + correction)
            issues = _mapping_errors(mapping, required)
            if not issues:
                break
        if issues:
            raise RuntimeError("Карта локаций не принята: " + str(issues))
        with map_path.open("x", encoding="utf-8") as stream:
            json.dump({"source_key": source_key, "mapping": mapping}, stream, ensure_ascii=False, indent=2)
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for scene in scenes:
        groups.setdefault(mapping["scenes"][str(scene["номер"])], []).append(scene)
    semaphore = asyncio.Semaphore(4)

    async def group_plan(location: str, group: list[Mapping[str, Any]]) -> tuple[str, dict]:
        async def ask_group(prompt: str) -> Any:
            answer = await ask_json(
                f"Все эти сцены относятся к ОДНОЙ физической локации {location}. "
                "Нужен ровно ОДИН общий паспорт; не разделяй место по времени или названиям.\n" + prompt
            )
            if isinstance(answer, dict) and isinstance(answer.get("locations"), dict) and len(answer["locations"]) != 1:
                return {**answer, "group_error": "Требуется ровно один паспорт для группы"}
            return answer

        async with semaphore:
            fragment = await load_spatial_plan(folder / location / "plan.json", group, registry, ask_group, **({"master_prompt": passport_prompt} if passport_prompt is not None else {}))
        if len(fragment["locations"]) != 1:
            raise RuntimeError(f"Группа {location}: нужен ровно один паспорт")
        fragment = copy.deepcopy(fragment)
        passport = next(iter(fragment["locations"].values()))
        passport["id"] = location
        fragment["locations"] = {location: passport}
        for binding in fragment["scenes"].values():
            binding["location_id"] = location
        issues = plan_problems(fragment, group)
        if issues:
            raise RuntimeError(f"Группа {location}: {issues}")
        return location, fragment

    # Await all groups even when one fails: completed independent fragments
    # remain durable, and no tasks continue making calls after this returns.
    answers = await asyncio.gather(*(group_plan(loc, group) for loc, group in groups.items()), return_exceptions=True)
    failures = [answer for answer in answers if isinstance(answer, BaseException)]
    if failures:
        raise RuntimeError("Не все паспорта готовы: " + "; ".join(str(exc) for exc in failures))
    results = [answer for answer in answers if not isinstance(answer, BaseException)]
    merged: dict[str, Any] = {"locations": {}, "scenes": {}}
    for _, fragment in results:
        merged["locations"].update(fragment["locations"])
        merged["scenes"].update(fragment["scenes"])
    issues = plan_problems(merged, scenes)
    if issues:
        raise RuntimeError("Собранный пространственный план не принят: " + str(issues))
    with path.open("x", encoding="utf-8") as stream:
        json.dump({"source_key": source_key, "plan": merged}, stream, ensure_ascii=False, indent=2)
    return merged
