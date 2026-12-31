"""Semantic recovery for rejected scene shots, preserving accepted child checkpoints."""
from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.services.adaptive_batching import adaptive_ordered_batches
from app.services.plan_cinema import shot_inputs


def renumber_shots(rows: list[dict[str, Any]], scene_number: int, offset: int) -> list[dict[str, Any]]:
    """Rename exact shot references together; never replace substrings in prose."""
    mapping = {str(row["id"]): f"S{scene_number}-K{offset + i}" for i, row in enumerate(rows, 1)}
    if len(mapping) != len(rows):
        raise ValueError("Adaptive shots: duplicate shot IDs inside a batch")

    def rename(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: rename(item) for key, item in value.items()}
        if isinstance(value, list):
            return [rename(item) for item in value]
        return mapping.get(value, value) if isinstance(value, str) else value

    answer = rename(rows)
    for index, row in enumerate(answer, offset + 1):
        row["порядок"] = index
    return answer


def validate_scene_shots(rows: list[Any], scene: Any, speech: Any, *, registry: Any,
                         logic: Any, dialogue_ids: list[int] | None = None,
                         prior: list[dict] | None = None) -> list[str]:
    """Validate a candidate before accepting it, including its preceding boundary."""
    from app.services.plan_cinema.shot_filming import filming_problems
    from app.services.plan_cinema.shot_logic_coverage import logic_coverage_problems
    from app.services.plan_cinema.shot_state import compact_shots, sparse_shot_problems

    issues = logic_coverage_problems(rows, logic or {})
    # фон_код выводится из покрываемых звеньев Логики, а не из ответа модели:
    # только так шот с улицы и шот из галереи гарантированно получают свой фон.
    shot_inputs.assign_shot_backgrounds(rows, logic or {})
    issues.extend(shot_inputs.shot_background_problems(rows, logic or {}))
    issues.extend(filming_problems(rows, registry or [], require_mode=True, validate_character_codes=False))
    issues.extend(sparse_shot_problems(rows))
    combined = list(prior or []) + rows
    try:
        compact_shots(combined, scene.get("начальное_состояние", {}))
    except ValueError as exc:
        issues.append(str(exc))
    if dialogue_ids is None:
        prepared = shot_inputs.prepare_shots_logic(logic or {}, speech)
        dialogue_ids = [
            beat["реплика"] for beat in shot_inputs.logic_beats(prepared)
            if type(beat.get("реплика")) is int
        ]
    expected = dialogue_ids
    actual = []
    for row in rows:
        refs = row.get("реплики_ids") if isinstance(row, dict) else None
        if not isinstance(refs, list) or any(type(ref) is not int for ref in refs):
            issues.append("Шоты требуют список целочисленных реплики_ids")
        else:
            actual.extend(refs)
    if actual != expected:
        issues.append("Шоты потеряли, повторили или переставили исходные реплики")
    return issues


async def generate_scene_shots(project: Any, node_key: str, scene: dict, speech: dict,
                               background: dict | None, *, registry: Any, logic: Any,
                               space: Any = None) -> Any:
    """Plan consecutive portions of at most two beats before any model request."""
    return await recover_scene_shots(project, node_key, scene, speech, background,
                                     registry=registry, logic=logic, space=space,
                                     max_batch_size=2)


async def recover_scene_shots(project: Any, node_key: str, scene: dict, speech: dict,
                              background: dict | None, *, registry: Any, logic: Any,
                              space: Any = None, max_batch_size: int | None = None) -> Any:
    from app.services.plan_cinema import nodes
    from app.services.plan_cinema.shot_state import compact_shots, hydrate_shots

    speech = speech if isinstance(speech, Mapping) else {}
    units_mode = shot_inputs.is_units_logic(logic)
    full_space: list[dict[str, Any]] | None = None
    if units_mode:
        logic = shot_inputs.prepare_shots_logic(logic, speech)
        full_space = shot_inputs.space_cards_for_scene(space, logic)
    timeline = shot_inputs.logic_beats(logic)
    if not timeline:
        raise RuntimeError(
            "Шоты не прошли проверку: нет таймлайна или единиц Логики для безопасного деления"
        )
    declared = [beat.get("порядок") for beat in timeline]
    if len(set(declared)) != len(declared):
        raise ValueError("Adaptive shots: ambiguous timeline IDs")
    # Неиспользуемые реплики сцены не обязательны для Логики и не блокируют деление.
    # v4: без скрытого batch-контекста и без принудительного финального якоря.
    # Одно звено Логики показывается одним шотом или одной парой; дубли не нужны.
    identity = {"validation": "shots-child-v4", "scene": scene, "speech": speech, "logic": logic, "background": background,
                "registry": registry, "model": nodes.node_llm_choice(project, node_key),
                "master": nodes._read_master(project, node_key, nodes._shots_spec(units_mode))}
    if units_mode:
        identity["space"] = full_space
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    checkpoint_dir = Path(project.data_dir) / "shots-adaptive" / digest

    async def call(beats: list[dict], prior: list[list[dict]]) -> list[dict]:
        previous = [row for part in prior for row in part]
        initial = scene.get("начальное_состояние", {})
        if previous:
            initial = hydrate_shots(previous, initial)[-1]["пространство"]["state"]
        subscene = copy.deepcopy(scene)
        subscene["начальное_состояние"] = initial
        if previous:
            # Последний принятый шот — опора для правила сторон и
            # непрерывности камеры между пачками. Это данные, а не приписка.
            subscene["предыдущий_шот"] = copy.deepcopy(previous[-1])
        if units_mode:
            sublogic = shot_inputs.batch_logic(logic, beats)
            subspace = shot_inputs.space_cards_for_batch(full_space, beats)
        else:
            sublogic = copy.deepcopy(logic)
            sublogic["таймлайн"] = beats
            subspace = None
        ids = [beat["порядок"] for beat in beats]
        refs = [beat["реплика"] for beat in beats if isinstance(beat.get("реплика"), int)]
        from loguru import logger

        logger.info("[#{}] {}: сцена {}, звенья Логики {}, принято кадров {}",
                    getattr(project, "id", "?"), node_key, scene["номер"], ids, len(previous))
        extra: dict[str, Any] = {}
        if units_mode:
            extra = {"units_mode": True, "space": subspace}
        answer = await nodes._plan_scene_shots(project, node_key, subscene, speech, background,
                                               registry=registry, logic=sublogic, _batch_mode=True,
                                               **extra)
        if answer.problems:
            raise RuntimeError("Пачка Шотов не принята: " + "; ".join(answer.problems[:6]))
        rows = renumber_shots(answer.kadry, int(scene["номер"]), len(previous))
        shot_inputs.assign_shot_backgrounds(rows, sublogic)
        issues = validate_scene_shots(rows, scene, speech, registry=registry,
                                      logic=sublogic, dialogue_ids=refs, prior=previous)
        if issues:
            raise RuntimeError("; ".join(issues))
        compacted = compact_shots(previous + rows, scene.get("начальное_состояние", {}))
        logger.info("[#{}] {}: сцена {}, часть принята, звенья Логики {}, кадров {}",
                    getattr(project, "id", "?"), node_key, scene["номер"], ids, len(rows))
        return compacted[len(previous):]

    parts = await adaptive_ordered_batches(timeline, call=call, checkpoint_dir=checkpoint_dir,
                                           identity=identity, initial_oversize=max_batch_size is None,
                                           max_batch_size=max_batch_size)
    rows = [row for part in parts for row in part]
    shot_inputs.assign_shot_backgrounds(rows, logic)
    for index, row in enumerate(rows):
        filming = row.get("съемка") or {}
        splice = filming.get("стык")
        if isinstance(splice, dict):
            splice["следующий"] = rows[index + 1]["id"] if index + 1 < len(rows) else None
            if index + 1 < len(rows) and splice.get("тип") == "конец сцены":
                splice["тип"] = "склейка"
                splice["причина"] = "Продолжение следующего логического звена той же сцены."
    issues = validate_scene_shots(rows, scene, speech, registry=registry, logic=logic)
    if issues:
        raise RuntimeError("; ".join(issues))
    return nodes._ShotAttempt(compact_shots(rows, scene.get("начальное_состояние", {})), [])
