"""Materialize edited canonical plan-cinema results in the caller's transaction.

No model calls, semantic rewriting, or commit. Unsupported canonical documents
fail explicitly instead of pretending a disk-only edit updated the project.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm.attributes import flag_modified


class ResultMaterializationError(ValueError):
    pass


# Only these are authored primary results, not request manifests or diagnostics.
_PRIMARY = {
    "plan_scenes.json": "scenes", "dialogues.json": "dialogues", "shots.json": "shots",
    "scene_logic.json": "logic", "camera.json": "camera", "plan_backgrounds.json": "backgrounds",
    "locations.json": "locations", "backgrounds-v2.json": "backgrounds_v2",
    "qc_report.json": "unsupported", "shots_fix_report.json": "unsupported",
    "shots_check_report.json": "unsupported", "style_report.json": "unsupported",
    "image_prompts_report.json": "unsupported",
}


def _rows(payload: dict, key: str, *, allow_empty: bool = False) -> list[dict]:
    rows = payload.get(key)
    if not isinstance(rows, list) or (not rows and not allow_empty) or any(not isinstance(x, dict) for x in rows):
        raise ResultMaterializationError(f"{key}: требуется список объектов")
    return rows


def prepare_result(node_key: str, path: Path, text: str) -> tuple[str, dict] | None:
    """Parse/validate transport shape before touching artifact, metadata or DB."""
    kind = _PRIMARY.get(path.name)
    # Cast's primary output is gpt_reply.txt; raw replies are diagnostics, not DB input.
    if path.name == "gpt_reply.txt" and "pk_cast" in node_key:
        kind = "cast"
    if kind is None:
        return None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ResultMaterializationError("Результат ноды должен быть JSON-объектом") from exc
    if not isinstance(payload, dict):
        raise ResultMaterializationError("Результат ноды должен быть JSON-объектом")
    if kind == "scenes":
        rows = _rows(payload, "сцены", allow_empty=True)
        numbers = [r.get("номер") for r in rows]
        if numbers != list(range(1, len(rows) + 1)):
            raise ResultMaterializationError("Сцены: номера должны идти подряд от 1 без повторов")
        for row in rows:
            for count_field in ("возврат_к_сцене",):
                try:
                    int(row.get(count_field) or 0)
                except (TypeError, ValueError) as exc:
                    raise ResultMaterializationError(f"Сцена {row['номер']}: {count_field} должен быть числом") from exc
            for name in ("место", "событие", "сцена"):
                if not isinstance(row.get(name), str):
                    raise ResultMaterializationError(f"Сцена {row['номер']}: {name} должен быть строкой")
            for name in ("персонажи", "предметы", "id_плана"):
                if not isinstance(row.get(name), list):
                    raise ResultMaterializationError(f"Сцена {row['номер']}: {name} должен быть списком")
        points = _rows(payload, "пункты", allow_empty=True)
        if any(not isinstance(p.get("код"), str) or not isinstance(p.get("текст"), str) for p in points):
            raise ResultMaterializationError("Пункты: нужны строки код и текст")
    elif kind == "dialogues":
        _rows(payload, "сцены", allow_empty=True)
    elif kind == "shots":
        for op in _rows(payload, "ops", allow_empty=True):
            fields = op.get("fields")
            if (not isinstance(op.get("frame_uuid"), str) or not isinstance(fields, dict)
                    or not isinstance(fields.get("кадры"), list)):
                raise ResultMaterializationError("Шоты: нужны frame_uuid и fields.кадры")
    elif kind == "cast":
        _rows(payload, "персонажи", allow_empty=True)
    elif kind in {"logic", "camera"}:
        if not isinstance(payload.get("сцены"), dict):
            raise ResultMaterializationError("Результат: сцены должен быть объектом")
    else:
        raise ResultMaterializationError(
            f"{path.name}: применение загруженного результата в БД пока не поддерживается; файл не изменён"
        )
    return kind, payload


async def materialize_result(session: Any, project: Any, prepared: tuple[str, dict]) -> str:
    from app.services.plan_cinema import apply
    from app.services.plan_cinema.nodes import _ensure_scene_cells, _scene_attrs

    kind, payload = prepared
    if kind == "scenes":
        rows = payload["сцены"]
        frames = await _ensure_scene_cells(session, project, rows, rows)
        # The helper patches existing cells when their count matches. Replace
        # their authored state as well, preserving stable UUIDs for graph links.
        for frame, row in zip(frames, rows, strict=True):
            frame.attrs = copy.deepcopy(_scene_attrs(row, list(row["id_плана"])))
            frame.meaning = row["событие"]
            frame.voiceover_text = ""
            frame.image_prompt = ""
            frame.animation_prompt = ""
        await session.flush()
        return f"Сцены по плану: сцен {len(rows)}, пунктов {len(payload['пункты'])}; результат обновлён пользователем"
    if kind == "cast":
        from app.services.db_apply import _normalize_character_card

        characters = payload["персонажи"]
        codes = [_normalize_character_card(card)["code"] for card in characters]
        if len(codes) != len(set(codes)):
            raise ResultMaterializationError("Персонажи: повторный код")
        await apply.write_entities(session, project, characters=characters)
        await apply.archive_characters_not_in(session, project, set(codes))
        return f"Персонажи: {len(characters)}; результат обновлён пользователем"
    frames = await apply.load_scenes(session, project)
    by_number = {int(f.number): f for f in frames}
    by_uuid = {str(f.uuid): f for f in frames}
    changes: list[tuple[Any, dict]] = []
    if kind == "dialogues":
        # Persisted dialogues.json omits silent scenes. Reset them explicitly so
        # deleting a speech row does not leave an old utterance in the database.
        speeches = {n: {"тип": "нет", "реплики": []} for n in by_number}
        seen = set()
        for row in payload["сцены"]:
            number = row.get("номер")
            if number not in by_number or number in seen:
                raise ResultMaterializationError(f"Диалоги: неизвестный/повторный номер сцены {number}")
            seen.add(number)
            speech = row.get("речь")
            if isinstance(speech, list):
                speech = {"тип": row.get("тип"), "реплики": speech}
            if not isinstance(speech, dict):
                speech = {"тип": row.get("тип"), "реплики": row.get("реплики", [])}
            speeches[number] = apply.validate_scene_speech(speech, scope=f"сцена {number}")
        changes = [(f, {"речь": speeches[n]}) for n, f in by_number.items()]
        count = sum(bool(s["реплики"]) for s in speeches.values())
        summary = f"Диалоги: сцен с речью {count}, сцен всего {len(frames)}; результат обновлён пользователем"
    elif kind == "shots":
        shots: dict[str, list] = {uuid: [] for uuid in by_uuid}
        seen = set()
        for op in payload["ops"]:
            uuid = op["frame_uuid"]
            if uuid not in by_uuid or uuid in seen:
                raise ResultMaterializationError(f"Шоты: неизвестная/повторная сцена {uuid}")
            seen.add(uuid)
            shots[uuid] = op["fields"]["кадры"]
        changes = [(frame, {"кадры": shots[uuid]}) for uuid, frame in by_uuid.items()]
        summary = f"Шоты: сцен {len(changes)}, кадров {sum(len(p['кадры']) for _, p in changes)}; результат обновлён пользователем"
    else:
        field = "логика_сцены" if kind == "logic" else "постановка_камеры"
        values: dict[str, dict] = {uuid: {} for uuid in by_uuid}
        seen = set()
        for key, value in payload["сцены"].items():
            frame = by_uuid.get(str(key))
            if frame is None and str(key).isdigit():
                frame = by_number.get(int(key))
            if frame is None or not isinstance(value, dict):
                raise ResultMaterializationError(f"Результат: неизвестная сцена {key} или неверный объект")
            uuid = str(frame.uuid)
            if uuid in seen:
                raise ResultMaterializationError(f"Результат: повторная сцена {key}")
            seen.add(uuid)
            values[uuid] = value
        changes = [(frame, {field: values[uuid]}) for uuid, frame in by_uuid.items()]
        summary = f"Результат обновлён пользователем: сцен {len(changes)}"
    # All references/shapes have been resolved before the first live write.
    for frame, patch in changes:
        await apply.write_scene_attrs(session, project, str(frame.uuid), copy.deepcopy(patch))
    return summary


def sync_result_metadata(project: Any, node_key: str, path: Path, text: str, summary: str | None = None) -> None:
    meta = copy.deepcopy(project.meta or {})
    at = datetime.now(UTC).isoformat()
    entry = dict(meta.setdefault("gpt_operator_results", {}).get(node_key) or {})
    entry.update(at=at, replyPreview=summary or text[:2000], outputPaths=[str(path)],
                 resultVersion=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                 resultSource="user_edit", resultPath=str(path))
    if summary:
        # This is authored data, not a model/semantic verdict. Never retain a
        # misleading old pass badge or stale counters copied from prior output.
        entry.pop("gateStatus", None)
    meta["gpt_operator_results"][node_key] = entry
    cfg = dict(meta.setdefault("excel_gpt_nodes", {}).get(node_key) or {})
    cfg.update(lastReplyPath=str(path), lastReplyAt=at)
    if summary:
        cfg.pop("gateStatus", None)
    meta["excel_gpt_nodes"][node_key] = cfg
    project.meta = meta
    try:
        flag_modified(project, "meta")
    except Exception:
        pass
