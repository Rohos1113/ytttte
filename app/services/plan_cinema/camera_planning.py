"""Camera compatibility export from Shots; legacy response validators retained."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

_CAMERA = {"положение", "высота", "цель", "видимые_персонажи", "видимое_пространство"}
_ROW = {"shot_id", "крупность", "ракурс", "камера_начало", "движение", "камера_конец"}
_MOVEMENT = {"тип", "начало", "траектория", "окончание"}
_TRANSITION = {"shot_id", "тип", "приём", "обоснование", "начало", "конец"}
_TRANSITION_TYPES = {"склейка", "непрерывный переход", "продолжение композиции", "конец сцены"}


def camera_schema_problems(
    payload: Any, shot_ids: list[str], *, require_extended: bool = False, check_links: bool = False,
) -> list[str]:
    """Check transport/schema and exact id coverage only; no directing judgement."""
    if not isinstance(payload, dict) or set(payload) != {"шоты"} or not isinstance(payload["шоты"], list):
        return ["Камера: требуется объект с единственным списком шоты"]
    problems: list[str] = []
    ids: list[str] = []

    def strings(value: Any, keys: set[str], label: str) -> None:
        if not isinstance(value, dict) or set(value) != keys:
            problems.append(f"{label}: неверные поля")
        elif any(not isinstance(value[key], str) or not value[key].strip() for key in keys):
            problems.append(f"{label}: нужны непустые строки")

    for index, row in enumerate(payload["шоты"], 1):
        label = f"Камера {index}"
        extended = isinstance(row, dict) and "переход_к_следующему" in row
        expected_fields = _ROW | {"переход_к_следующему"} if extended else _ROW
        if not isinstance(row, dict) or set(row) != expected_fields or (require_extended and not extended):
            problems.append(f"{label}: неверные поля")
            continue
        if not isinstance(row["shot_id"], str):
            problems.append(f"{label}: shot_id должен быть строкой")
        else:
            ids.append(row["shot_id"])
        if not isinstance(row["крупность"], str) or not row["крупность"].strip():
            problems.append(f"{label}: нужна крупность")
        strings(row["ракурс"], {"горизонтальный", "вертикальный", "показ"}, label + " ракурс")
        movement = row["движение"]
        movement_fields = _MOVEMENT | {"задача", "темп"} if extended else _MOVEMENT
        if not isinstance(movement, dict) or set(movement) != movement_fields:
            problems.append(f"{label} движение: неверные поля")
        elif any(not isinstance(value, str) for value in movement.values()) or not movement["тип"].strip():
            problems.append(f"{label} движение: нужны строки и непустой тип")
        elif extended and (not movement["задача"].strip() or not movement["темп"].strip()):
            problems.append(f"{label} движение: нужны задача и темп")
        if extended:
            transition = row["переход_к_следующему"]
            if not isinstance(transition, dict) or set(transition) != _TRANSITION:
                problems.append(f"{label} переход: неверные поля")
            else:
                if transition["shot_id"] is not None and not isinstance(transition["shot_id"], str):
                    problems.append(f"{label} переход: shot_id должен быть строкой или null")
                if any(not isinstance(transition[key], str) for key in _TRANSITION - {"shot_id"}):
                    problems.append(f"{label} переход: нужны строки")
                elif transition["тип"] not in _TRANSITION_TYPES or not transition["обоснование"].strip():
                    problems.append(f"{label} переход: нужны допустимый тип и обоснование")
                if check_links and row["shot_id"] in shot_ids:
                    position = shot_ids.index(row["shot_id"])
                    following = shot_ids[position + 1] if position + 1 < len(shot_ids) else None
                    if transition["shot_id"] != following:
                        problems.append(f"{label} переход: неверный следующий shot_id")
                    if (transition["тип"] == "конец сцены") != (following is None):
                        problems.append(f"{label} переход: конец сцены только после последнего shot_id")
        for field in ("камера_начало", "камера_конец"):
            camera = row[field]
            if not isinstance(camera, dict) or set(camera) != _CAMERA:
                problems.append(f"{label} {field}: неверные поля")
                continue
            strings({k: v for k, v in camera.items() if k != "видимые_персонажи"}, _CAMERA - {"видимые_персонажи"}, label + " " + field)
            visible = camera["видимые_персонажи"]
            if not isinstance(visible, list):
                problems.append(f"{label} {field}: видимые_персонажи должен быть списком")
            else:
                for person in visible:
                    strings(person, {"код", "видимость", "положение"}, label + " персонаж")
    if len(ids) != len(set(ids)) or len(shot_ids) != len(set(shot_ids)) or set(ids) != set(shot_ids):
        problems.append("Камера: shot_id должны покрывать исходные шоты ровно один раз")
    return problems


def _valid_prefix(rows: list[dict], shot_ids: list[str], *, require_extended: bool = False) -> list[dict]:
    accepted: list[dict] = []
    for row, expected in zip(rows, shot_ids, strict=False):
        if not isinstance(row, dict) or row.get("shot_id") != expected:
            break
        if camera_schema_problems({"шоты": [row]}, [expected], require_extended=require_extended):
            break
        accepted.append(copy.deepcopy(row))
    return accepted


def _recover_prefix(
    directory: Path, shot_ids: list[str], *, require_extended: bool = False,
) -> tuple[list[dict], str]:
    from app.services.plan_cinema.camera_recovery import extract_complete_camera_rows

    best: list[dict] = []
    origin = ""
    for text_path in sorted(directory.glob("attempt-*.txt")):
        # Directory includes the exact source hash; unrelated responses never enter it.
        if not text_path.with_suffix(".json").is_file():
            continue
        rows = _valid_prefix(
            extract_complete_camera_rows(text_path.read_text(encoding="utf-8")), shot_ids,
            require_extended=require_extended,
        )
        if len(rows) > len(best):
            best, origin = rows, str(text_path)
    return best, origin


def _save_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _camera_staging_issues(payload: Any, job: dict) -> list[str]:
    """Камера не добавляет людей и не берёт позы мимо кадра.

    Место и поза заданы шотами; камера выбирает только точку съёмки. Код в
    ``видимых_персонажах`` обязан быть в ``кто_где``/``позах`` своего шота.
    """
    from app.services.plan_cinema.staging_lock import check_camera_staging

    if not isinstance(payload, dict):
        return []
    rows = payload.get("шоты")
    return check_camera_staging(rows if isinstance(rows, list) else [], job.get("cards") or [],
                                job.get("registry") or [])


async def run_camera(session: Any, project: Any, *, node_key: str) -> Any:
    """Validate all current Shots, then export their camera compatibility cache.

    No model, prompt, retry, old camera plan or response checkpoint is read.
    Preflight all scenes before the first write so a missing late filming block
    cannot leave an apparently successful partial camera run.
    """
    from app.services.plan_cinema import nodes as n
    from app.services.plan_cinema.shot_camera import camera_plan_from_attrs

    apply = n._apply()
    frames = await apply.load_scenes(session, project)
    registry = n._registry_list(await apply.load_characters(session, project))
    prepared: list[tuple[str, dict[str, Any]]] = []
    for frame in frames:
        scene_id = n._scene_dict(frame)["id"]
        value = camera_plan_from_attrs(frame.attrs or {}, registry)
        prepared.append((scene_id, value))
    if not prepared:
        raise ValueError("Камера: нет текущих кадров; перезапустите Шоты")
    results: dict[str, Any] = {}
    for scene_id, value in prepared:
        await apply.write_scene_attrs(session, project, scene_id, {"постановка_камеры": value})
        results[scene_id] = value
    await session.commit()
    artifact = apply.save_artifact(project, node_key, "camera.json", {"сцены": results})
    count = sum(len(value["шоты"]) for value in results.values())
    return n.NodeResult(reply_text=f"Камера: съемка из Шотов, сцен {len(results)}, шотов {count}; без LLM",
                        output_paths=[artifact])
