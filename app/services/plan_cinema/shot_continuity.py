"""Детерминированная проверка непрерывности персонажей по одним шотам.

Проверка не читает Логику/Пространство: только поля шота. Ищет два класса
ошибок, которые LLM-аудит пропускает:

1. персонаж был в кадре, а в следующем шоте в кадре отсутствует (и его уход
   не описан ни действием, ни явным «вне кадра»);
2. персонаж сменил место по ``кто_где``, но ни в одном из двух действий нет
   перемещения/входа/выхода.

Возвращаемые записи совместимы с аудит-нарушениями
(``code``/``shot``/``detail``) и с проблемами целостности.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

_CHAR_CODE_RE = re.compile(r"\bc\d{2,}\b", re.IGNORECASE)
_EXIT_RE = re.compile(
    r"(?iu)"
    r"(уход|уходит|ушёл|ушел|уходят|уходя|выход|выходит|вышел|вышла|"
    r"покида|покину|скрыва|исчеза|отворач|уезжа|уезжает|уводит|увозит|"
    r"выводит|уносит)"
)
_MOVE_RE = re.compile(
    r"(?iu)"
    r"(уход|уходит|ушёл|ушел|уходят|уходя|выход|выходит|вышел|выходит|"
    r"покида|покину|скрыва|исчеза|отворач|уезжа|уезжает|уводит|увозит|"
    r"выводит|уносит|вход|входит|вошёл|вошел|въезжа|"
    r"переходит|переступил|переступает|проходит|прошел|прошёл|подходит|"
    r"подошёл|подошел|отходит|отошёл|отошел|приближается|приблизился|"
    r"шаг|шагает|шагнул|идёт|идет|бежит|бежал|возвращается|вернулся|"
    r"встаёт|встает|встал|садится|сел|села|опускается|опустился|"
    r"ложится|лёг|лег|поднимается|поднялся|берёт|берет|взял|"
    r"перемещает|переместил|передвигает|отодвигает|придвигает|"
    r"поворачивается|разворачивается|наклоняется|наклонился|"
    r"переносит|перенёс|перенес|завершает)"
)


def _endpoint_codes(shot: Mapping[str, Any], side: str) -> set[str] | None:
    camera = shot.get("съемка")
    if not isinstance(camera, Mapping):
        return None
    endpoint = camera.get(side)
    if not isinstance(endpoint, Mapping):
        return None
    rows = endpoint.get("видимые")
    if not isinstance(rows, list):
        return None
    return {
        str(row["код"]).strip()
        for row in rows
        if isinstance(row, Mapping) and str(row.get("код") or "").strip()
    }


def _first_frame_codes(shot: Mapping[str, Any]) -> set[str] | None:
    codes = _endpoint_codes(shot, "начало")
    if codes is not None:
        return codes
    return _endpoint_codes(shot, "конец")


def _last_frame_codes(shot: Mapping[str, Any]) -> set[str] | None:
    codes = _endpoint_codes(shot, "конец")
    if codes is not None:
        return codes
    return _endpoint_codes(shot, "начало")


def _all_frame_codes(shot: Mapping[str, Any]) -> set[str] | None:
    parts: list[set[str]] = []
    for side in ("начало", "конец"):
        codes = _endpoint_codes(shot, side)
        if codes is not None:
            parts.append(codes)
    if not parts:
        return None
    return set().union(*parts)


def _text_codes(shot: Mapping[str, Any]) -> set[str]:
    blob = f"{shot.get('кто_где') or ''} {shot.get('позы') or ''}"
    return {str(m).lower() for m in _CHAR_CODE_RE.findall(blob)}


def _action(shot: Mapping[str, Any]) -> str:
    return str(shot.get("действие") or "")


def _where_text(shot: Mapping[str, Any], code: str) -> str:
    """Кусок ``кто_где`` про данного персонажа (без соседних персонажей)."""
    blob = " ".join(str(shot.get("кто_где") or "").split())
    if not blob:
        return ""
    markers = list(_CHAR_CODE_RE.finditer(blob))
    if not markers:
        return ""
    wanted = code.lower()
    pieces: list[str] = []
    for index, marker in enumerate(markers):
        if marker.group(0).lower() != wanted:
            continue
        start = marker.end()
        end = markers[index + 1].start() if index + 1 < len(markers) else len(blob)
        text = blob[start:end].strip(" —:;.,")
        if text:
            pieces.append(text)
    return " ".join(pieces).lower()


def _explained(text: str, pattern: re.Pattern[str]) -> bool:
    return bool(pattern.search(text or ""))


def shot_continuity_repair_manifest(audit_report: Mapping[str, Any]) -> dict[str, Any]:
    """Манифест ремонта шотов по кодовым находкам ``shots_audit_report.json``.

    Для потерянного персонажа в целевой шот дописывается его уход из кадра;
    для перемещения — действие перемещения. Формат совместим с
    ``patch_repair.apply_manifest``.
    """
    from app.services.plan_cinema.patch_repair import SCHEMA

    patches: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for scene in audit_report.get("сцены") or []:
        if not isinstance(scene, Mapping):
            continue
        raw_number = scene.get("номер")
        if raw_number is None:
            continue
        try:
            scene_no = int(raw_number)
        except (TypeError, ValueError):
            continue
        for row in scene.get("violations") or []:
            if not isinstance(row, Mapping) or row.get("источник") != "код":
                continue
            kind = str(row.get("kind") or "")
            target = str(row.get("to_shot") or "")
            character = str(row.get("character") or "").lower()
            if not target or not character:
                arrow = str(row.get("shot") or "")
                if "→" in arrow:
                    target = arrow.split("→", 1)[1].strip()
            if not target or not character:
                continue
            if kind == "person_lost":
                text = f"{character} уходит из кадра."
                marker = "LOST"
            elif kind == "person_moved":
                text = f"{character} перемещается."
                marker = "MOVE"
            else:
                continue
            key = (scene_no, target, text)
            if key in seen:
                continue
            seen.add(key)
            patches.append(
                {
                    "id": f"CONT-{marker}-{scene_no}-{target}-{character}",
                    "issue": (
                        f"Непрерывность шотов: {character} "
                        f"{'пропал из кадра' if marker == 'LOST' else 'сменил место'}."
                    ),
                    "source": "shots_audit_report.json: кодовые находки",
                    "operations": [
                        {
                            "op": "shot_text_append",
                            "scene": scene_no,
                            "shot_ids": [target],
                            "field": "действие",
                            "text": text,
                        }
                    ],
                }
            )
    return {
        "schema": SCHEMA,
        "batch_id": "shot-continuity-repair",
        "patches": patches,
    }


def shot_continuity_repair_manifest_from_findings(
    findings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """То же, но по свежим находкам детектора текущих шотов."""
    report = {
        "сцены": [
            {
                "номер": finding.get("scene"),
                "violations": [{**finding, "источник": "код"}],
            }
            for finding in findings
            if isinstance(finding, Mapping)
        ]
    }
    return shot_continuity_repair_manifest(report)


def shot_continuity_problems(
    shots: Sequence[Mapping[str, Any]],
    *,
    scene_number: int | None = None,
) -> list[dict[str, Any]]:
    """Найти разрывы между соседними шотами одной сцены.

    Пустой список — разрывов не обнаружено. Каждая запись содержит
    ``kind``: ``person_lost`` | ``person_moved``, с идентификаторами кадров.
    """
    items = [shot for shot in shots if isinstance(shot, Mapping)]
    out: list[dict[str, Any]] = []
    for index in range(len(items) - 1):
        prev, nxt = items[index], items[index + 1]
        prev_id = str(prev.get("id") or f"#{index + 1}")
        next_id = str(nxt.get("id") or f"#{index + 2}")

        prev_out = _last_frame_codes(prev)
        next_all = _all_frame_codes(nxt)
        next_text_codes = _text_codes(nxt)
        prev_exit = _explained(_action(prev), _EXIT_RE)
        next_exit = _explained(_action(nxt), _EXIT_RE)

        if prev_out and next_all is not None:
            for code in sorted(prev_out - next_all):
                if not code.lower().startswith("c"):
                    continue
                if code.lower() not in next_text_codes:
                    # Персонаж исчез и из текста следующего шота — это уже
                    # отдельный класс (выбыл из сцены), здесь не утверждаем.
                    continue
                if prev_exit or next_exit:
                    continue
                out.append(
                    {
                        "kind": "person_lost",
                        "code": "R-AUDIT-PERSON",
                        "scene": scene_number,
                        "shot": f"{prev_id}→{next_id}",
                        "from_shot": prev_id,
                        "to_shot": next_id,
                        "character": code.lower(),
                        "detail": (
                            f"Персонаж {code.lower()} есть в кадре {prev_id}, "
                            f"но отсутствует во всех видимых {next_id}; "
                            "уход/выход не описан в действии."
                        ),
                        "evidence": (
                            f"видимые {prev_id}: {', '.join(sorted(prev_out))}; "
                            f"видимые {next_id}: {', '.join(sorted(next_all))}; "
                            f"кто_где {next_id}: {str(nxt.get('кто_где') or '')[:300]}"
                        ),
                    }
                )

        space = nxt.get("пространство")
        changes = space.get("changes") if isinstance(space, Mapping) else None
        if isinstance(changes, list):
            for change in changes:
                if not isinstance(change, Mapping):
                    continue
                code = str(change.get("entity") or "").lower()
                if not code.startswith("c"):
                    continue
                field = str(change.get("field") or "").lower()
                if field not in ("zone", "где", "место", "location", "локация"):
                    continue
                before = str(change.get("from") or "").strip()
                after = str(change.get("to") or change.get("after") or "").strip()
                if not before or not after or before == after:
                    continue
                if _explained(_action(prev), _MOVE_RE) or _explained(_action(nxt), _MOVE_RE):
                    continue
                out.append(
                    {
                        "kind": "person_moved",
                        "code": "R-AUDIT-SPACE",
                        "scene": scene_number,
                        "shot": f"{prev_id}→{next_id}",
                        "from_shot": prev_id,
                        "to_shot": next_id,
                        "character": code,
                        "detail": (
                            f"Персонаж {code} между {prev_id} и {next_id} "
                            "оказался в другом месте, но ни в одном действии нет "
                            "перемещения/входа/выхода."
                        ),
                        "evidence": (
                            f"{prev_id}: {before[:300]}; {next_id}: {after[:300]}; "
                            f"действие {prev_id}: {_action(prev)[:200]}; "
                            f"действие {next_id}: {_action(nxt)[:200]}"
                        ),
                    }
                )
    return out
