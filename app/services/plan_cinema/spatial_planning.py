"""Frozen spatial planning for a complete scene sequence, before shot generation."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from app.services.plan_cinema.spatial_contract import validate_passport, validate_spatial_shots


def plan_problems(plan: Any, scenes: Sequence[Mapping[str, Any]]) -> list[str]:
    if not isinstance(plan, dict) or set(plan) != {"locations", "scenes"}:
        return ["План пространства: нужны ровно locations и scenes"]
    locations, bindings = plan["locations"], plan["scenes"]
    if not isinstance(locations, dict) or not locations or not isinstance(bindings, dict):
        return ["План пространства: locations/scenes должны быть объектами"]
    issues: list[str] = []
    for key, passport in locations.items():
        if isinstance(passport, dict) and "description" in passport:
            if set(passport) != {"id", "revision", "description"}:
                issues.append(f"{key}: нужны только id, revision и description")
            if not isinstance(passport.get("description"), str) or not passport["description"].strip():
                issues.append(f"{key}: нужно полное непустое описание локации")
            if type(passport.get("revision")) is not int or passport["revision"] < 1:
                issues.append(f"{key}: revision должен быть положительным целым")
        else:
            issues.extend(f"{key}: {item}" for item in validate_passport(passport))
        if isinstance(passport, dict) and passport.get("id") != key:
            issues.append(f"{key}: id паспорта не совпадает с ключом")
    required = {str(scene["номер"]) for scene in scenes}
    if len(required) != len(scenes):
        issues.append("Номера исходных сцен должны быть уникальны")
    if set(bindings) != required:
        issues.append("Привязки должны покрывать все сцены ровно один раз")
    for key, binding in bindings.items():
        if not isinstance(binding, dict) or set(binding) != {"location_id", "initial_state"}:
            issues.append(f"Сцена {key}: нужны location_id/initial_state")
            continue
        location = binding.get("location_id")
        if not isinstance(location, str) or location not in locations:
            issues.append(f"Сцена {key}: неизвестная локация")
            continue
        state = binding.get("initial_state")
        if not isinstance(state, dict):
            issues.append(f"Сцена {key}: initial_state должен быть объектом")
            continue
        # Every declared initial state is validated by the same transition checker.
        passport = locations[location]
        if isinstance(passport, dict) and not validate_passport(passport):
            zone = passport["zones"][0]["id"]
            probe = [{"id": "initial", "пространство": {
                "camera": {"zone": zone, "target": zone, "axis_side": "A"},
                "changes": [],
            }}]
            issues.extend(f"Сцена {key}: {item}" for item in validate_spatial_shots(probe, passport, state))
    seen: set[str] = set()
    for scene in scenes:
        binding = bindings.get(str(scene["номер"]))
        if not isinstance(binding, dict):
            continue
        loc = binding.get("location_id")
        if not isinstance(loc, str):
            continue
        if loc in seen and binding.get("initial_state"):
            issues.append(f"Сцена {scene['номер']}: повторный initial_state запрещён")
        seen.add(loc)
    return issues


def render_location_prompt(template: str, scenes: Any, registry: Any = None) -> str:
    """Substitute once: source text containing placeholders stays unmodified."""
    import re

    values = {"СЦЕНЫ": json.dumps(scenes, ensure_ascii=False),
              "РЕЕСТР": json.dumps(registry if registry is not None else [], ensure_ascii=False)}
    if "{{СЦЕНЫ}}" not in template:
        raise ValueError("Шаблон локаций должен содержать {{СЦЕНЫ}}")
    return re.sub(r"\{\{(СЦЕНЫ|РЕЕСТР)\}\}", lambda match: values[match[1]], template)


async def load_spatial_plan(
    path: Path, scenes: Sequence[Mapping[str, Any]], registry: Sequence[Mapping[str, Any]],
    ask_json: Callable[[str], Awaitable[Any]],
    *, master_prompt: str | None = None,
) -> dict[str, Any]:
    source = {"version": 1, "scenes": list(scenes), "registry": list(registry)}
    source_key = hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            raise RuntimeError("Повреждён сохранённый пространственный план: требуется объект")
        if saved.get("source_key") == source_key:
            saved_issues = plan_problems(saved.get("plan"), scenes)
            if saved_issues:
                raise RuntimeError("Повреждён сохранённый пространственный план: " + str(saved_issues))
            return saved["plan"]
        # Сцены/реестр изменились: паспорт устарел. Не отказываем — сохраняем
        # прежнюю версию рядом как архив и строим новую по текущим источникам.
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        backup = path.with_name(f"{path.stem}.old-{stamp}.json")
        try:
            saved_bytes = path.read_bytes()
            backup.write_bytes(saved_bytes)
            logger.warning(
                "spatial plan: источники изменились, прежняя версия в {}", backup.name
            )
        except OSError:
            logger.warning("spatial plan: прежнюю версию не удалось сохранить рядом")
        try:
            path.unlink()
        except OSError:
            pass
    template = master_prompt if master_prompt is not None else (
        Path(__file__).resolve().parents[3] / "templates" / "node_groups" / "plan_cinema" / "locations_passport_ru.md"
    ).read_text(encoding="utf-8")
    prompt = render_location_prompt(template, scenes, registry)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_name("spatial-layout-request.txt").write_text(prompt, encoding="utf-8")
    previous: Any = None
    issues: list[str] = []
    for _ in range(2):
        correction = "" if previous is None else "\nИсправь предыдущий план:\n" + json.dumps({"plan": previous, "problems": issues}, ensure_ascii=False)
        previous = await ask_json(prompt + correction)
        issues = plan_problems(previous, scenes)
        if not issues:
            seen: set[str] = set()
            for scene in scenes:
                binding = previous["scenes"][str(scene["номер"])]
                loc = binding["location_id"]
                if loc in seen and binding["initial_state"]:
                    issues.append(f"Сцена {scene['номер']}: повторный initial_state запрещён")
                seen.add(loc)
        if not issues:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as stream:
                json.dump({"source_key": source_key, "plan": previous}, stream, ensure_ascii=False, indent=2)
            return previous
    raise RuntimeError("Пространственные паспорта не приняты: " + json.dumps(issues, ensure_ascii=False))
