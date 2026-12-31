"""Жёсткая фиксация мизансцены в шотах и в постановке камеры.

Место и поза человека в сцене задаются один раз, в первом кадре, где он
появляется. Дальше они неизменны, пока сам шот не объявит изменение в
``пространстве.changes`` (поле ``zone`` или ``pose``). Между кадрами меняется
только точка съёмки и крупность, но не расстановка людей и мебели.

Камера (нода «Камера») показывает ровно тех, кто есть в кадре: код из
``видимых_персонажей`` обязан присутствовать в ``кто_где``/``позах`` этого
шота. Придумывать новых людей, «переставлять» их или брать позу из головы
нельзя — позу камера берёт из шота как есть.

Проверки детерминированные, без модели: сравнивается текст ``кто_где`` и
``поз`` по каждому коду персонажа; расхождение без объявленного изменения —
ошибка. Проверки работают на выходе ноды, до записи кадров в базу, поэтому
битая раскадровка не доезжает до генерации картинок.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

#: Код персонажа реестра.
_CODE_RE = re.compile(r"\bc\d{2,}\b")

#: Граница предложения/клаузы в текстах «кто_где» и «позы».
_BOUNDARY_RE = re.compile(r"[.;!?]\s")

#: Поля пространства, которые считаются изменением мизансцены.
STAGING_FIELDS: tuple[str, ...] = ("zone", "pose")


def _norm(value: Any) -> str:
    return " ".join(str(value or "").split()).strip(" .,;")


def _tokens(registry: Sequence[Mapping[str, Any]]) -> dict[str, tuple[str, ...]]:
    """Код персонажа → варианты упоминания (код и имя)."""
    out: dict[str, tuple[str, ...]] = {}
    for person in registry:
        if not isinstance(person, Mapping):
            continue
        code = str(person.get("id") or "").strip()
        if not _CODE_RE.fullmatch(code):
            continue
        values = [code]
        name = _norm(person.get("имя"))
        if name:
            values.append(name.lower())
        out[code] = tuple(values)
    return out


def _mentions(segment: str, token: str) -> re.Match[str] | None:
    pattern = rf"(?<![a-zа-яё0-9]){re.escape(token)}(?![a-zа-яё0-9])"
    return re.search(pattern, segment)


def _segment(text: str, tokens: Sequence[str]) -> str | None:
    """Фрагмент текста, который описывает этого человека.

    Берётся от первого упоминания кода или имени до границы предложения:
    «Аделфус (c03) стоит в проходе перед отцом (c01)…» → для c03 весь хвост
    клаузы, для c01 — от «(c01)» вперёд. Сравнение дословное: если модель
    переписала место другими словами, это и есть перестановка.
    """
    normalized = _norm(text)
    if not normalized:
        return None
    low = normalized.lower()
    start: int | None = None
    for token in tokens:
        match = _mentions(low, token)
        if match is None:
            continue
        if start is None or match.start() < start:
            start = match.start()
    if start is None:
        return None
    tail = normalized[start:]
    boundary = _BOUNDARY_RE.search(tail)
    if boundary is not None:
        tail = tail[: boundary.start()]
    # Упоминание кода стоит в скобках: «…отцом (c01), к востоку…». Отсекаем
    # само упоминание, чтобы сравнивать только описание места.
    tail = re.sub(r"^\(?\s*c\d{2,}\s*\)?[\s,;:.—-]*", "", tail, flags=re.IGNORECASE)
    for token in tokens:
        tail = re.sub(
            rf"^\(?\s*{re.escape(token)}\s*\)?[\s,;:.—-]*", "", tail, flags=re.IGNORECASE
        )
        tail = re.sub(r"^\(?\s*c\d{2,}\s*\)?[\s,;:.—-]*", "", tail, flags=re.IGNORECASE)
    tail = _norm(tail)
    return tail or None


def _changes(shot: Mapping[str, Any]) -> dict[str, set[str]]:
    """Объявленные изменения шота: код → набор полей (`zone`, `pose`, …)."""
    out: dict[str, set[str]] = {}
    space = shot.get("пространство")
    if not isinstance(space, Mapping):
        return out
    changes = space.get("changes")
    if not isinstance(changes, list):
        return out
    for change in changes:
        if not isinstance(change, Mapping):
            continue
        entity = change.get("entity")
        field = change.get("field")
        if isinstance(entity, str) and isinstance(field, str):
            out.setdefault(entity.strip(), set()).add(field)
    return out


def _label(shot: Mapping[str, Any], index: int) -> str:
    value = str(shot.get("id") or "").strip()
    return value or f"шот {index}"


def check_staging_lock(
    shots: Sequence[Any], registry: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Проверить, что места и позы людей меняются только объявленно.

    ``shots`` — карточки одного кадра сцены в порядке съёмки. Пустой список
    проблем — мизансцена зафиксирована. Каждая проблема — предложение для
    блока «Исправь»: модель может пересобрать кадры и устранить её сразу.
    """
    people = _tokens(registry)
    if not people:
        return []
    problems: list[str] = []
    place: dict[str, str] = {}
    pose: dict[str, str] = {}
    for index, raw in enumerate(shots, 1):
        if not isinstance(raw, Mapping):
            continue
        label = _label(raw, index)
        changes = _changes(raw)
        who_where = raw.get("кто_где")
        poses = raw.get("позы")
        for code, tokens in people.items():
            declared = changes.get(code, set())

            current_place = _segment(str(who_where or ""), tokens)
            if current_place is not None:
                previous = place.get(code)
                if previous is not None and current_place != previous and "zone" not in declared:
                    problems.append(
                        f"{label}: положение {code} изменено без изменения в действии — "
                        f"было «{previous}», стало «{current_place}»"
                    )
                place[code] = current_place

            current_pose = _segment(str(poses or ""), tokens)
            if current_pose is not None:
                previous_pose = pose.get(code)
                if previous_pose is not None and current_pose != previous_pose and "pose" not in declared:
                    problems.append(
                        f"{label}: поза {code} изменена без изменения в действии — "
                        f"была «{previous_pose}», стала «{current_pose}»"
                    )
                pose[code] = current_pose
    return problems


def present_codes(shot: Mapping[str, Any], registry: Sequence[Mapping[str, Any]]) -> set[str]:
    """Коды персонажей, реально описанные в кадре (кто_где или позы)."""
    people = _tokens(registry)
    found: set[str] = set()
    for field in ("кто_где", "позы"):
        text = str(shot.get(field) or "")
        for code, tokens in people.items():
            if _segment(text, tokens) is not None:
                found.add(code)
    return found


def check_camera_staging(
    camera_rows: Sequence[Any],
    shots: Sequence[Mapping[str, Any]],
    registry: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Проверить, что камера показывает только людей этого шота.

    Коды в ``видимые_персонажи`` обязаны быть в реестре и присутствовать в
    ``кто_где``/``позах`` своего шота. Людей и позы камера не придумывает.
    """
    people = _tokens(registry)
    by_id = {
        str(shot.get("id") or "").strip(): shot
        for shot in shots
        if isinstance(shot, Mapping) and str(shot.get("id") or "").strip()
    }
    problems: list[str] = []
    for raw in camera_rows:
        if not isinstance(raw, Mapping):
            continue
        shot_id = str(raw.get("shot_id") or "").strip()
        shot = by_id.get(shot_id)
        if shot is None:
            continue
        allowed = present_codes(shot, registry)
        for field in ("камера_начало", "камера_конец"):
            camera = raw.get(field)
            if not isinstance(camera, Mapping):
                continue
            visible = camera.get("видимые_персонажи")
            if not isinstance(visible, list):
                continue
            for row in visible:
                if not isinstance(row, Mapping):
                    continue
                code = str(row.get("код") or "").strip()
                if _CODE_RE.fullmatch(code):
                    if code not in people:
                        problems.append(f"{shot_id} {field}: {code} нет в реестре персонажей")
                    elif code not in allowed:
                        problems.append(
                            f"{shot_id} {field}: камера показывает {code}, "
                            "которого нет в этом кадре — место и позу не добавлять"
                        )
    return problems
