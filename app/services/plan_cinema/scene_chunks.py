"""Lossless sentence chunks and deterministic merging for plan-cinema scenes.

No I/O and no model calls. Inputs to ``merge_chunk_replies`` are normalized
``parse_plan_reply`` pairs; outputs use the same pair shape.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Sequence
from typing import Any


class SceneChunkError(ValueError):
    """The input cannot be chunked or merged without losing information."""


# A period in these tokens is not by itself a sentence boundary. This is a
# conservative Russian prose splitter, not a linguistic sentence tokenizer.
_ABBREVIATIONS = frozenset({
    "г", "гг", "ул", "д", "кв", "стр", "рис", "им", "тов", "гр", "проф",
    "акад", "доц", "т", "е", "п", "н", "др", "см", "напр", "руб", "коп",
    "обл", "пос", "пер", "пр", "тел", "ред", "сост", "вв", "в", "ч", "мин",
})
_CLOSERS = '\"\'»”’)]}'
_TIME = re.compile(
    r"внутри\s*,?\s*без дневного света|без дневного света|поздн(?:ий|яя) вечер|"
    r"ранн(?:ее|ий) утро|рассвет|сумерки|полдень|полночь|утро|день|вечер|ночь",
    re.IGNORECASE,
)


def _period_is_internal(text: str, pos: int) -> bool:
    before, after = text[:pos], text[pos + 1:]
    if before and after and before[-1].isdigit() and after[0].isdigit():
        return True
    token = re.search(r"([A-Za-zА-Яа-яЁё]+)$", before)
    if not token:
        return False
    word = token.group(1)
    # Initials, including А.С. Пушкин and А. С. Пушкин.
    if len(word) == 1 and word.isupper() and re.match(r"\s*[A-ZА-ЯЁ]", after):
        return True
    if word.casefold() in _ABBREVIATIONS:
        return True
    return False


def _sentence_ends(text: str) -> list[int]:
    ends: list[int] = []
    pos = 0
    while pos < len(text):
        if text[pos] not in ".!?…":
            pos += 1
            continue
        line_start = text.rfind("\n", 0, pos) + 1
        line_end = text.find("\n", pos)
        heading_line = text[line_start:line_end if line_end >= 0 else len(text)].strip()
        if re.fullmatch(
            r"(?:глава|часть|книга|том)\s+[^.!?]+\.?|пролог\.?|эпилог\.?",
            heading_line, re.IGNORECASE,
        ):
            pos += 1
            continue
        if text[pos] == "." and _period_is_internal(text, pos):
            pos += 1
            continue
        end = pos + 1
        while end < len(text) and text[end] in ".!?…":
            end += 1
        while end < len(text) and text[end] in _CLOSERS:
            end += 1
        rest = text[end:]
        # «Стой!» — крикнул Иван. / — Стой! — Иван схватил дверь.
        # Attribution after a speech dash belongs to the same sentence.
        if re.match(r"[ \t]+[—–-][ \t]+", rest):
            pos = end
            continue
        if end == len(text) or (rest and rest[0].isspace()):
            following = rest.lstrip()
            if not following or following[0].isupper() or following[0] in '«\"—–-':
                ends.append(end)
        pos = end
    if not ends or ends[-1] != len(text):
        ends.append(len(text))
    return ends


def split_sentence_chunks(text: str, limit: int = 4000) -> list[str]:
    """Return chunks of at most ``limit`` characters; ``''.join == text``.

    Cuts occur only after whole sentences (including closing quotes). Heading
    lines without sentence punctuation stay attached to the following sentence.
    A single overlong sentence/heading-plus-sentence raises ``SceneChunkError``;
    no truncation or character-level fallback is performed.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    last_end = 0
    for end in _sentence_ends(text):
        if end - start <= limit:
            last_end = end
            continue
        if last_end <= start:
            raise SceneChunkError(
                f"Предложение с позиции {start} длиннее лимита {limit} символов"
            )
        chunks.append(text[start:last_end])
        start = last_end
        if end - start > limit:
            raise SceneChunkError(
                f"Предложение с позиции {start} длиннее лимита {limit} символов"
            )
        last_end = end
    if start < len(text):
        chunks.append(text[start:])
    return chunks


def _ordered_union(left: Sequence[Any], right: Sequence[Any]) -> list[Any]:
    result = list(left)
    for value in right:
        if value not in result:
            result.append(copy.deepcopy(value))
    return result


def _place_key(scene: dict[str, Any]) -> tuple[str, str] | None:
    place = str(scene.get("место") or "").strip().casefold()
    if not place:
        return None
    head, _, tail = place.partition(",")
    time = _TIME.search(tail)
    # Without a known time require the entire description to match, rather
    # than silently equating an unspecified time with daytime.
    return (re.sub(r"\s+", " ", head), time.group(0).casefold() if time else tail)


_TEMPORAL_GAP = re.compile(
    r"\b(?:на\s+)?следующ\w*\s+(?:день|утр\w*|вечер\w*|ноч\w*|недел\w*|месяц\w*)"
    r"|\b(?:день|утр\w*|вечер\w*|ноч\w*)\s+следующ\w*"
    r"|\b(?:через|спустя)\s+(?:\S+\s+){0,4}"
    r"(?:секунд\w*|минут\w*|час\w*|дн\w*|день|дня|сут\w*|недел\w*|месяц\w*|лет|год\w*)"
    r"|\b(?:завтра|назавтра|послезавтра)\b"
    r"|\bпосле\s+сна\b|\b(?:просыпа\w*|проснул\w*|пробужд\w*)\b",
    re.IGNORECASE,
)


def _has_temporal_gap(scene: dict[str, Any], point_text: dict[str, str]) -> bool:
    descriptions = [str(scene.get(key) or "") for key in ("место", "сцена", "событие", "примечание")]
    descriptions.extend(point_text.get(code, "") for code in scene.get("id_плана") or [])
    return any(_TEMPORAL_GAP.search(text) for text in descriptions)


def _can_join(left: dict[str, Any], right: dict[str, Any]) -> bool:
    for scene in (left, right):
        if scene.get("сцена_вставка") or scene.get("возврат_к_сцене") or scene.get("продолжение_фона"):
            return False
    if _place_key(left) is None or _place_key(left) != _place_key(right):
        return False
    combined = {"номер", "id_плана", "место", "персонажи", "предметы", "сцена", "событие", "примечание", "кадров_макс"}
    # Unknown metadata must not be overwritten during coalescing.
    return all(left.get(k) == right.get(k) for k in left.keys() | right.keys() if k not in combined)


def _join_scene(left: dict[str, Any], right: dict[str, Any]) -> None:
    for key in ("id_плана", "персонажи", "предметы"):
        if key in left or key in right:
            left[key] = _ordered_union(left.get(key) or [], right.get(key) or [])
    for key in ("сцена", "событие", "примечание"):
        if key in left or key in right:
            left[key] = "\n".join(str(s[key]) for s in (left, right) if s.get(key))
    if "кадров_макс" in left or "кадров_макс" in right:
        # The merged scene is a new aggregate, not either local shot budget.
        # The following shots node determines its budget from the full action.
        left["кадров_макс"] = 0


def merge_chunk_replies(
    replies: Sequence[tuple[Sequence[tuple[str, str]], Sequence[dict[str, Any]]]],
) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
    """Renumber local P/scene IDs, remap returns, coalesce adjacent same-place scenes.

    Local IDs belong to their own chunk; an unresolved reference is an error,
    never guessed to refer to a previous chunk. Input objects are not mutated.
    Returns/inserts are retained as separate scenes. Text/event/note are joined
    with newlines; lists use ordered union; other metadata is preserved.
    """
    points: list[tuple[str, str]] = []
    point_text: dict[str, str] = {}
    scenes: list[dict[str, Any]] = []
    number_maps: list[dict[int, int]] = []
    origins: list[tuple[int, int]] = []
    for chunk_index, (local_points, local_scenes) in enumerate(replies):
        point_map: dict[str, str] = {}
        for code, text in local_points:
            if code in point_map:
                raise SceneChunkError(f"chunk {chunk_index + 1}: duplicate point {code}")
            new_code = f"P{len(points) + 1}"
            point_map[code] = new_code
            points.append((new_code, text))
            point_text[new_code] = text
        number_map: dict[int, int] = {}
        number_maps.append(number_map)
        for source in local_scenes:
            item = copy.deepcopy(source)
            old_number = int(item["номер"])
            if old_number in number_map:
                raise SceneChunkError(f"chunk {chunk_index + 1}: duplicate scene {old_number}")
            try:
                item["id_плана"] = _ordered_union([], [point_map[code] for code in item["id_плана"]])
            except KeyError as exc:
                raise SceneChunkError(f"chunk {chunk_index + 1}: unknown point {exc}") from exc
            # Keep return references local until all scenes have final IDs.
            if scenes and not _has_temporal_gap(item, point_text) and _can_join(scenes[-1], item):
                _join_scene(scenes[-1], item)
                number_map[old_number] = len(scenes)
            else:
                item["номер"] = len(scenes) + 1
                number_map[old_number] = item["номер"]
                scenes.append(item)
                origins.append((chunk_index, int(item.get("возврат_к_сцене") or 0)))
    for scene, (chunk_index, return_to) in zip(scenes, origins, strict=True):
        if return_to:
            try:
                scene["возврат_к_сцене"] = number_maps[chunk_index][return_to]
            except KeyError as exc:
                raise SceneChunkError(f"chunk {chunk_index + 1}: unknown return scene {return_to}") from exc
    return points, scenes
