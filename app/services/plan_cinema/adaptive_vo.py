"""Semantic VO batches: source sentences, chronological ownership, exact text gates."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.services.adaptive_batching import adaptive_ordered_batches
from app.services.plan_cinema import vo_shots as vo


def source_sentences(text: str) -> list[dict[str, Any]]:
    """Keep complete source sentences (a punctuation-free source is one unit)."""
    parts = re.split(r'(?<=[.!?…])\s+|\n\s*\n', text.strip())
    result: list[dict[str, Any]] = []
    for part in parts:
        if not vo.normalize_words(part):
            if result:
                result[-1]["text"] += " " + part
            continue
        result.append({"id": len(result) + 1, "text": part})
    if not result:
        raise ValueError("VO source contains no words")
    return result


def exact_source_rows(text: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate word order, then restore original case/punctuation from source spans."""
    if not rows or any(not isinstance(row, dict) or not vo.normalize_words(str(row.get("закадр") or "")) for row in rows):
        raise ValueError("VO: empty or invalid output rows")
    if not vo.same_words(text, " ".join(str(row["закадр"]) for row in rows)):
        raise ValueError("VO: source words lost, duplicated or reordered")
    matches = list(re.finditer(r"[^\W_]+", text, re.UNICODE))
    offset = 0
    restored = []
    for row in rows:
        count = len(vo.normalize_words(str(row["закадр"])))
        start = 0 if offset == 0 else matches[offset].start()
        offset += count
        end = matches[offset].start() if offset < len(matches) else len(text)
        restored.append({**row, "закадр": text[start:end].strip()})
    return restored


async def partition(project: Any, node_key: str, scenes: list[dict[str, Any]], text: str, master: str) -> list[dict[str, Any]]:
    from app.services.plan_cinema import nodes

    units = source_sentences(text)
    numbers = [int(scene["номер"]) for scene in scenes]
    if not numbers or numbers != sorted(set(numbers)):
        raise ValueError("VO requires unique chronological scene numbers")

    async def call(part, prior):
        prior_rows = [row for batch in prior for row in batch]
        lower = numbers.index(prior_rows[-1]["номер"]) if prior_rows else 0
        selected = scenes[lower:]
        chunk = " ".join(unit["text"] for unit in part)
        prompt = nodes._render_vo(master, СЦЕНЫ=nodes._json(nodes._vo_scene_rows(selected)), ЗАКАДР=chunk)
        if part != units:
            prompt += (
                "\n\n## Частичный исходный VO — приоритет над общими правилами\n"
                "Разложи ТОЛЬКО переданный кусок. Верни сцены с номер и закадр; "
                "разрешено подмножество выбранных сцен; начни с текущей сцены-владельца или следующей. "
                "Продолжай её или переходи последовательно к следующей, без пропусков и возвратов. "
                "Каждая строка — непустой дословный непрерывный кусок; не дописывай остальной VO. "
                "Одна исходная фраза может пересекать границу сцен. Принятые владельцы (только контекст):\n"
                + nodes._json(prior_rows)
            )
        payload = await nodes._ask_json(project, node_key, prompt, "Дословные куски исходного VO по выбранным сценам.")
        raw = payload.get("сцены")
        if not isinstance(raw, list):
            raise ValueError("VO partition requires сцены list")
        rows = exact_source_rows(chunk, raw)
        found = [int(row["номер"]) for row in rows]
        expected_start = lower
        # A new batch can continue the current scene or start its successor.
        if prior_rows and found[0] == numbers[min(lower + 1, len(numbers) - 1)]:
            expected_start = min(lower + 1, len(numbers) - 1)
        if found != numbers[expected_start:expected_start + len(found)]:
            raise ValueError("VO ownership must be chronological without skipped scenes")
        if part[-1]["id"] == units[-1]["id"] and found[-1] != numbers[-1]:
            raise ValueError("VO final source sentence must cover the final scene")
        if part == units:
            problems = vo.scene_chunk_problems(numbers, rows, text)
            if problems:
                raise ValueError("; ".join(problems))
        return [{"номер": int(row["номер"]), "закадр": row["закадр"]} for row in rows]

    batches = await adaptive_ordered_batches(
        units, call=call,
        checkpoint_dir=Path(project.data_dir) / "vo-adaptive" / node_key / "partition",
        identity={"version": 1, "scenes": scenes, "text": text, "master": master,
                  "model": nodes.node_llm_choice(project, node_key)},
    )
    merged: list[dict[str, Any]] = []
    for batch in batches:
        for row in batch:
            if merged and merged[-1]["номер"] == row["номер"]:
                merged[-1]["закадр"] += " " + row["закадр"]
            else:
                merged.append(dict(row))
    merged = exact_source_rows(text, merged)
    problems = vo.scene_chunk_problems(numbers, merged, text)
    if problems:
        raise ValueError("VO final partition: " + "; ".join(problems))
    return merged


async def scene_shots(project: Any, node_key: str, job: dict[str, Any], registry: Any) -> list[dict[str, Any]]:
    from app.services.plan_cinema import nodes

    text, scene = job["scene_vo"], job["scene"]
    units = source_sentences(text)
    master = nodes._read_vo_prompt(project, nodes.VO_SHOTS_PROMPT, node_key)

    async def call(part, prior):
        selected_text = " ".join(unit["text"] for unit in part)
        previous = [row for batch in prior for row in batch]
        selected_scene = scene
        if part != units:
            selected_scene = {**scene, "сцена": selected_text,
                              "контекст_исходной_сцены": scene.get("сцена", "")}
        attempt = await nodes._plan_scene_shots(
            project, node_key, selected_scene, job["speech"], job["background"],
            scene_vo=selected_text, registry=registry, _batch_mode=True,
        )
        rows = nodes._kadry_in_order(attempt.kadry)
        from app.services.plan_cinema.shot_dialogue import insert_source_dialogue

        rows = [insert_source_dialogue(row, job["speech"]) for row in rows]
        accepted_refs = [ref for row in previous for ref in row.get("реплики_ids", [])]
        refs = [ref for row in rows for ref in row.get("реплики_ids", [])]
        expected = list(range(len(accepted_refs) + 1, len(accepted_refs) + len(refs) + 1))
        if refs != expected:
            raise ValueError("VO dialogue references repeated, skipped or reordered")
        if part[-1]["id"] == units[-1]["id"]:
            total = len(job["speech"].get("реплики") or [])
            if accepted_refs + refs != list(range(1, total + 1)):
                raise ValueError("VO final portion must cover all remaining dialogue references")
        problems = list(attempt.problems) + vo.shots_partition_problems(selected_text, rows)
        if not rows or problems:
            raise ValueError("VO shots rejected: " + "; ".join(problems))
        return exact_source_rows(selected_text, rows)

    batches = await adaptive_ordered_batches(
        units, call=call,
        checkpoint_dir=Path(project.data_dir) / "vo-adaptive" / node_key / f"scene-{scene['номер']}",
        identity={"version": 1, "scene": scene, "text": text, "speech": job["speech"],
                  "background": job["background"], "registry": registry, "master": master,
                  "model": nodes.node_llm_choice(project, node_key)},
    )
    rows = exact_source_rows(text, [row for batch in batches for row in batch])
    rows = [{**row, "id": f"S{scene['номер']}-K{index}", "порядок": index} for index, row in enumerate(rows, 1)]
    problems = vo.shots_partition_problems(text, rows)
    if problems:
        raise ValueError("VO final shots: " + "; ".join(problems))
    return rows
