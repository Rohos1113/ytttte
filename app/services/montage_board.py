"""Данные для панели монтажа над нодой assemble (кадры × медиа × Excel)."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from loguru import logger
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Frame, Project
from app.orchestrator.steps.generate_images import (
    _XLSX_ROWS_PERSONS,
    _find_ref_file,
    _find_ref_file_any,
    _parse_ref_ids,
    _resolve_plan_sheet,
)
from app.services.excel_characters import parse_persons_sheet
from app.services.montage_board_cache import (
    get_cached_plan_excel_cells,
    get_cached_source_prompts,
    probe_video_durations_parallel,
)
from app.services.montage_board_meta import montage_meta, public_board_meta
from app.services.montage_coverage_ops import (
    COVERAGE_ANGLE_CHOICES,
    COVERAGE_LIGHT_CHOICES,
    COVERAGE_MOVE_CHOICES,
    COVERAGE_PLAN_CHOICES,
    COVERAGE_VISUAL_TYPE_CHOICES,
    stitch_choices_for_ui,
)
from app.services.montage_frame_refs import (
    REF_KINDS,
    hidden_ref_ids,
    manual_refs_for_board,
)
from app.services.plan_shot2 import (
    MIN_SHOT2_VIDEO_PROMPT_LEN,
    ROW_IMAGE_PROMPT_2_V8,
    ROW_VIDEO_PROMPT_2_V8,
    SHOT2_PROMPT_ATTR,
    SHOT2_VIDEO_PROMPT_ATTR,
    Shot2ColumnInfo,
    find_parent_still_image,
    find_shot1_image,
    find_shot2_image,
    plan_column_for_frame,
    resolve_coverage_parent_png,
    shot2_video_file_pattern,
)
from app.services.shot2_timeline import split_voiceover_duration
from app.services.vo_shot_expand import (
    coverage_parent_shot_id,
    coverage_shot_id,
    find_coverage_parent_frame,
    is_coverage_leftover,
    is_shot_child,
    kadry_are_scene_shots,
    looks_like_scene_chain,
    parent_still_suppressed,
    planned_shots_from_attrs,
    uses_parent_still,
)
from app.services.xlsx_v8_import import (
    ROW_IMAGE_PROMPT_V8,
    ROW_VIDEO_PROMPT_V8,
    ROW_VOICEOVER_V8,
    _cell_text,
)


def _preview_url(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    # Кодируем path целиком — пробелы/кириллица иначе ломают <img>/<video>.
    # v=mtime — иначе после replace браузер/прокси может показать старый PNG
    # даже при новом uuid, если path совпал или UI держал кэш по query.
    try:
        mtime_i = int(path.stat().st_mtime)
    except OSError:
        mtime_i = 0
    return f"/api/files?path={quote(str(path), safe='')}&v={mtime_i}"


def _find_shot1_video(videos_dir: Path, frame_number: int) -> Path | None:
    if not videos_dir.is_dir():
        return None
    candidates = [p for p in videos_dir.glob(f"clip_{frame_number:03d}_*.mp4") if "_s2_" not in p.name]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _find_shot2_video(videos_dir: Path, frame_number: int) -> Path | None:
    if not videos_dir.is_dir():
        return None
    candidates = list(videos_dir.glob(shot2_video_file_pattern(frame_number)))
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _attr_ref_ids(raw: Any) -> list[str]:
    """ID рефов из attrs кадра: строка, список строк или список карточек."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        ids: list[str] = []
        for item in raw:
            if isinstance(item, dict):
                ids.extend(_parse_ref_ids(item.get("id") or item.get("код") or item.get("code") or ""))
            else:
                ids.extend(_parse_ref_ids(item))
        return _merge_ref_ids(ids)
    if isinstance(raw, dict):
        return _parse_ref_ids(raw.get("id") or raw.get("код") or raw.get("code") or "")
    return _parse_ref_ids(raw)


def _person_ids_from_attrs(attrs: dict[str, Any] | None) -> list[str]:
    src = attrs if isinstance(attrs, dict) else {}
    raw = (
        src.get("characters")
        or src.get("персонажи")
        or src.get("персонажи_сцены")
        or src.get("persons")
        or ""
    )
    return _attr_ref_ids(raw)


def _character_refs_for_ids(
    person_ids: list[str],
    *,
    chars_dir: Path,
    names: dict[str, str],
) -> list[dict[str, str | None]]:
    refs: list[dict[str, str | None]] = []
    for ref_id in person_ids:
        image_path = _find_ref_file_any(chars_dir, ref_id)
        refs.append(
            {
                "id": ref_id,
                "code": ref_id,
                "name": names.get(ref_id.lower(), ref_id),
                "image_url": _preview_url(image_path),
            }
        )
    return refs


_SHOT_REF_CODE_RE = re.compile(r"\b([ci]\d{2})\b", re.IGNORECASE)

_USED_REF_LOCATION_RE = re.compile(r"^Image\s+(\d+)\s*[—–-]\s*локация\b")
_USED_REF_CHARACTER_RE = re.compile(
    r"^Image\s+(\d+)\s*[—–-]\s*внешность\s+(\S+)(?:\s+«([^»]*)»)?"
)
_USED_REF_ITEM_RE = re.compile(
    r"^Image\s+(\d+)\s*[—–-]\s*предмет\s+(\S+)(?:\s+«([^»]*)»)?"
)
_USED_REF_PREVIOUS_RE = re.compile(
    r"^Image\s+(\d+)\s*[—–-]\s*прошлый кадр\s+(.+?)(?:\s+\(|$)"
)
_USED_REF_KIND_ORDER = {
    "location": 0,
    "character": 1,
    "item": 2,
    "previous": 3,
    "other": 4,
}


def _shot_still_path(data_dir: Path, shot_id: str) -> Path | None:
    """Картинка шота: images/<Sx-Ky>.png (или scenes/, shots/), пока нет — None."""
    if not shot_id:
        return None
    names = (f"{shot_id}.png", f"{shot_id.lower()}.png", f"{shot_id}.jpg", f"{shot_id}.webp")
    for sub in ("images", "shots", "scenes"):
        folder = data_dir / sub
        if not folder.is_dir():
            continue
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return candidate
    return None


def _shot_used_refs(
    item: dict[str, Any],
    *,
    data_dir: Path,
    chars_dir: Path,
    items_dir: Path,
    char_names: dict[str, str],
    item_names: dict[str, str],
    file_cache: dict[tuple[str, str, str], Path | None] | None = None,
    lit_locations: dict[str, Path] | None = None,
) -> list[dict[str, Any]]:
    """Рефы, реально перечисленные в Image 1…N промтов START/END шота."""
    raw_prompt = item.get("image_prompt")
    image_prompt: dict[str, Any] = raw_prompt if isinstance(raw_prompt, dict) else {}

    def resolve(key: tuple[str, str, str], load: Any) -> Path | None:
        if file_cache is None:
            return load()
        if key not in file_cache:
            file_cache[key] = load()
        return file_cache[key]

    out: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for phase in ("start", "end"):
        state = image_prompt.get(phase)
        if not isinstance(state, dict):
            continue
        descriptions = state.get("reference_descriptions")
        if not isinstance(descriptions, list):
            continue
        raw_location = state.get("location")
        location: dict[str, Any] = raw_location if isinstance(raw_location, dict) else {}
        raw_shot_data = state.get("shot_data")
        shot_data: dict[str, Any] = raw_shot_data if isinstance(raw_shot_data, dict) else {}
        raw_chain = shot_data.get("reference_chain")
        chain: dict[str, Any] = raw_chain if isinstance(raw_chain, dict) else {}
        raw_previous = chain.get("previous")
        previous: dict[str, Any] = raw_previous if isinstance(raw_previous, dict) else {}
        for raw_line in descriptions:
            if not isinstance(raw_line, str):
                continue
            line = raw_line.strip()
            if not line:
                continue
            entry: dict[str, Any] | None = None
            location_match = _USED_REF_LOCATION_RE.match(line)
            character_match = _USED_REF_CHARACTER_RE.match(line)
            item_match = _USED_REF_ITEM_RE.match(line)
            previous_match = _USED_REF_PREVIOUS_RE.match(line)
            if location_match:
                loc_code = str(
                    location.get("location_id") or location.get("code") or ""
                ).strip()
                raw_path = str(location.get("path") or "").strip()
                image_path: Path | None = None
                if raw_path:
                    image_path = Path(raw_path)
                    if not image_path.is_absolute():
                        image_path = data_dir / image_path
                # Images substitutes the current lit file for the saved base sheet.
                location_id = str(location.get("location_id") or "")
                image_path = (lit_locations or {}).get(location_id, image_path)
                name = str(item.get("место") or loc_code or "локация").strip()
                entry = {
                    "key": f"location:{loc_code.lower() or raw_path or name.lower()}",
                    "kind": "location",
                    "code": loc_code,
                    "name": name,
                    "image_url": _preview_url(image_path),
                    "description": line,
                    "image_index": int(location_match.group(1)),
                }
            elif character_match:
                code = character_match.group(2).strip().lower()
                image_path = resolve(
                    ("character", code, ""),
                    lambda c=code: _find_ref_file_any(chars_dir, c)
                    or _find_ref_file(chars_dir, c),
                )
                name = (
                    char_names.get(code)
                    or character_match.group(3)
                    or code
                ).strip()
                entry = {
                    "key": f"character:{code}",
                    "kind": "character",
                    "code": code,
                    "name": name,
                    "image_url": _preview_url(image_path),
                    "description": line,
                    "image_index": int(character_match.group(1)),
                }
            elif item_match:
                code = item_match.group(2).strip().lower()
                image_path = resolve(
                    ("item", code, ""),
                    lambda c=code: _find_ref_file_any(items_dir, c)
                    or _find_ref_file(items_dir, c),
                )
                name = (item_names.get(code) or item_match.group(3) or code).strip()
                entry = {
                    "key": f"item:{code}",
                    "kind": "item",
                    "code": code,
                    "name": name,
                    "image_url": _preview_url(image_path),
                    "description": line,
                    "image_index": int(item_match.group(1)),
                }
            elif previous_match:
                previous_name = previous_match.group(2).strip()
                previous_shot = str(previous.get("shot_id") or "").strip()
                previous_phase = str(previous.get("phase") or "start").strip().lower()
                if previous_phase not in ("start", "end"):
                    previous_phase = "start"
                if not previous_shot:
                    parts = previous_name.split()
                    previous_shot = parts[0] if parts else ""
                    if "END" in previous_name.upper():
                        previous_phase = "end"
                still_id = (
                    f"{previous_shot}-END" if previous_phase == "end" else previous_shot
                )
                image_path = (
                    resolve(
                        ("previous", still_id.lower(), previous_phase),
                        lambda s=still_id: _shot_still_path(data_dir, s),
                    )
                    if still_id
                    else None
                )
                entry = {
                    "key": (
                        f"previous:{previous_shot.lower()}:{previous_phase}"
                        if previous_shot
                        else f"previous:{previous_name.lower()}"
                    ),
                    "kind": "previous",
                    "code": previous_shot,
                    "name": previous_name,
                    "image_url": _preview_url(image_path),
                    "description": line,
                    "image_index": int(previous_match.group(1)),
                }
            else:
                index_match = re.match(r"^Image\s+(\d+)\b", line, re.IGNORECASE)
                entry = {
                    "key": f"other:{line.lower()}",
                    "kind": "other",
                    "code": "",
                    "name": line[:120],
                    "image_url": None,
                    "description": line,
                    "image_index": int(index_match.group(1)) if index_match else None,
                }
            key = entry["key"]
            index = entry["image_index"]
            if key in by_key:
                saved = by_key[key]
                if phase not in saved["phases"]:
                    saved["phases"].append(phase)
                saved[f"{phase}_index"] = index
                continue
            entry["phases"] = [phase]
            entry["start_index"] = index if phase == "start" else None
            entry["end_index"] = index if phase == "end" else None
            by_key[key] = entry
            out.append(entry)
    return out


def _merge_used_refs(shots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Склеивает рефы шотов кадра: уникальные картинки + где они используются."""
    merged: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for shot in shots:
        shot_id = str(shot.get("id") or "")
        for ref in shot.get("used_refs") or []:
            if not isinstance(ref, dict):
                continue
            key = str(ref.get("key") or "")
            if not key:
                continue
            entry = by_key.get(key)
            if entry is None:
                entry = {
                    "key": key,
                    "kind": str(ref.get("kind") or ""),
                    "code": str(ref.get("code") or ""),
                    "name": str(ref.get("name") or ""),
                    "image_url": ref.get("image_url"),
                    "description": str(ref.get("description") or ""),
                    "image_index": ref.get("image_index"),
                    "phases": list(ref.get("phases") or []),
                    "usages": [],
                }
                by_key[key] = entry
                merged.append(entry)
            entry["usages"].append(
                {
                    "shot_id": shot_id,
                    "start_index": ref.get("start_index"),
                    "end_index": ref.get("end_index"),
                }
            )
            for phase in ref.get("phases") or []:
                if phase not in entry["phases"]:
                    entry["phases"].append(phase)
    merged.sort(key=lambda ref: _USED_REF_KIND_ORDER.get(str(ref.get("kind")), 99))
    return merged


def _plan_shot_stills(
    data_dir: Path, frame: Any
) -> tuple[Path | None, Path | None, Path | None]:
    """Стиллы кадра из план-шотов (`shots/S1-K1.png`), когда нет `scenes/frame_NNN_*`.

    Старая схема называла картинки по номеру кадра и лежала в `scenes/`.
    План-кадры (plan_cinema) кладут PNG в `shots/<id>.png`, по 1..6 на кадр,
    и доска монтажа оставалась с пустыми ячейками: файлы на диске есть,
    а `find_shot1_image` их не видит — он ищет `scenes/frame_NNN_*.png`.
    """
    try:
        from app.services.vo_shot_expand import planned_shots_from_attrs

        cards = [c for c in planned_shots_from_attrs(frame) if str(c.get("id") or "").strip()]
    except Exception as e:  # noqa: BLE001 — доска не должна падать из-за плана
        logger.warning(
            "montage_board: план-шоты кадра {}: {}", getattr(frame, "number", "?"), e
        )
        return None, None, None
    if not cards:
        return None, None, None
    cards.sort(key=lambda c: (c.get("порядок") or 0))
    img1 = _shot_still_path(data_dir, str(cards[0]["id"]))
    img2 = _shot_still_path(data_dir, str(cards[1]["id"])) if len(cards) > 1 else None
    return img1, img2, None


def _planned_shots_payload(
    frame: Any,
    *,
    data_dir: Path,
    chars_dir: Path,
    items_dir: Path,
    backgrounds_dir: Path,
    char_names: dict[str, str],
    item_names: dict[str, str],
    lit_locations: dict[str, Path] | None = None,
) -> list[dict[str, Any]]:
    """Запланированные шоты кадра для доски: колонка на каждый, рефы шота."""
    from app.services.vo_shot_expand import planned_shots_from_attrs

    out: list[dict[str, Any]] = []
    file_cache: dict[tuple[str, str, str], Path | None] = {}
    for item in planned_shots_from_attrs(frame):
        shot_id = str(item.get("id") or "").strip()
        kto = str(item.get("кто") or "").strip()
        char_ids: list[str] = []
        for code in _SHOT_REF_CODE_RE.findall(kto):
            norm = code.lower()
            if norm not in char_ids:
                char_ids.append(norm)
        raw_props = item.get("предметы") or []
        prop_ids = [str(x).strip() for x in raw_props if isinstance(x, (str, int)) and str(x).strip()] if isinstance(raw_props, list) else []
        bg_code = str(item.get("фон_код") or "").strip()
        background_ref: dict[str, Any] | None = None
        if bg_code:
            background_ref = {
                "id": bg_code,
                "code": bg_code,
                "name": bg_code,
                "image_url": _preview_url(backgrounds_dir / f"{bg_code}.png"),
            }
        parent_id = item.get("parent_id")
        raw_contract = item.get("image_prompt")
        contract: dict[str, Any] = raw_contract if isinstance(raw_contract, dict) else {}
        raw_start = contract.get("start")
        start_state: dict[str, Any] = raw_start if isinstance(raw_start, dict) else {}
        raw_end = contract.get("end")
        end_state: dict[str, Any] = raw_end if isinstance(raw_end, dict) else {}
        out.append(
            {
                "id": shot_id,
                "parent_id": str(parent_id) if parent_id else None,
                "порядок": item.get("порядок"),
                "номер": item.get("номер"),
                "сцена": item.get("сцена"),
                "действие": str(item.get("действие") or ""),
                "фон": str(item.get("фон") or ""),
                "фон_код": bg_code,
                "кто": kto,
                "где": str(item.get("где") or ""),
                "место": str(item.get("место") or ""),
                "план": str(item.get("план") or ""),
                "позы": str(item.get("позы") or ""),
                "старт": item.get("старт"),
                "конец": item.get("конец"),
                "длительность": item.get("длительность"),
                "закадр": str(item.get("закадр") or ""),
                # Промт картинки шота: доска показывает его под кадром и даёт
                # прочитать/скопировать без похода в ноду «Правки кадров».
                "промт_картинки": str(
                    start_state.get("prompt")
                    or item.get("промт_картинки") or ""
                ),
                "промт_картинки_конец": str(
                    end_state.get("prompt")
                    or item.get("промт_картинки_конец") or ""
                ),
                "image_url": _preview_url(_shot_still_path(data_dir, shot_id)),
                "end_image_url": _preview_url(
                    _shot_still_path(data_dir, f"{shot_id}-END")
                ),
                "character_refs": _character_refs_for_ids(
                    char_ids, chars_dir=chars_dir, names=char_names
                ),
                "item_refs": _character_refs_for_ids(
                    prop_ids, chars_dir=items_dir, names=item_names
                ),
                "background_ref": background_ref,
                "used_refs": _shot_used_refs(
                    item,
                    data_dir=data_dir,
                    chars_dir=chars_dir,
                    items_dir=items_dir,
                    char_names=char_names,
                    item_names=item_names,
                    file_cache=file_cache,
                    lit_locations=lit_locations,
                ),
            }
        )
    return out


def _vo_parent_and_members(frames: list[Any], frame: Any) -> tuple[Any, list[Any]]:
    """VO-ячейка: родитель + шоты с тем же parent_uuid. Без coverage_parent_id."""
    from app.services.montage_scene_editor import scene_group

    return scene_group(frames, frame)


def _merge_ref_ids(*batches: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for batch in batches:
        for ref_id in batch:
            key = (ref_id or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(key)
    return out


def _item_ids_from_attrs(attrs: dict[str, Any] | None) -> tuple[list[str], dict[str, str]]:
    """Id предметов из attrs + имена, если items_seed — список карточек."""
    src = attrs if isinstance(attrs, dict) else {}
    names: dict[str, str] = {}
    ids: list[str] = []
    raw = src.get("items_seed") or src.get("предметы") or src.get("items") or src.get("shot01_props") or ""
    chunks: list[Any] = raw if isinstance(raw, list) else [raw]
    for item in chunks:
        if isinstance(item, dict):
            parsed = _parse_ref_ids(item.get("id") or item.get("код") or item.get("code") or "")
            if not parsed:
                continue
            rid = parsed[0]
            ids.append(rid)
            nm = str(item.get("имя") or item.get("name") or item.get("название") or "").strip()
            if nm:
                names[rid.lower()] = nm
        else:
            ids.extend(_parse_ref_ids(item))
    return _merge_ref_ids(ids), names


def _group_refs_for_frames(
    frames: list[Any],
    *,
    scenes_dir: Path,
    chars_dir: Path,
    items_dir: Path,
    excel_by_frame: dict[int, dict[str, Any]],
    char_names: dict[str, str],
    item_names: dict[str, str],
) -> dict[int, dict[str, Any]]:
    """Рефы VO-ячейки: still родителя, персонажи группы, предметы."""
    by_parent: dict[int, dict[str, Any]] = {}
    out: dict[int, dict[str, Any]] = {}
    for fr in frames:
        parent, members = _vo_parent_and_members(frames, fr)
        pno = int(parent.number)
        if pno not in by_parent:
            person_ids = _merge_ref_ids(
                _person_ids_from_attrs(parent.attrs),
                *[_person_ids_from_attrs(m.attrs) for m in members if int(m.number) != pno],
                _parse_ref_ids((excel_by_frame.get(pno) or {}).get("characters") or ""),
            )
            item_ids_all: list[str] = []
            seed_names: dict[str, str] = {}
            for member in members:
                ids, extra = _item_ids_from_attrs(member.attrs)
                item_ids_all = _merge_ref_ids(item_ids_all, ids)
                seed_names.update(extra)
            item_ids_all = _merge_ref_ids(
                item_ids_all,
                list((excel_by_frame.get(pno) or {}).get("item_ids") or []),
            )
            names_i = {**item_names, **seed_names}
            from app.services.montage_frame_refs import hidden_ref_ids

            hidden = {x.lower() for x in hidden_ref_ids(parent)}
            if hidden:
                person_ids = [i for i in person_ids if i.lower() not in hidden]
                item_ids_all = [i for i in item_ids_all if i.lower() not in hidden]
            parent_png = resolve_coverage_parent_png(scenes_dir, pno)
            parent_ref = {
                "number": pno,
                "label": f"родитель #{pno}",
                "image_url": _preview_url(parent_png),
            }
            chars = _character_refs_for_ids(person_ids, chars_dir=chars_dir, names=char_names)
            items = _character_refs_for_ids(item_ids_all, chars_dir=items_dir, names=names_i)
            by_parent[pno] = {
                "ref_parent": parent_ref,
                "group_character_refs": chars,
                "item_refs": items,
            }
        shared = by_parent[pno]
        still = find_coverage_parent_frame(frames, fr) if uses_parent_still(fr) else None
        if still is not None and int(still.number) == int(fr.number):
            still = None
        still_ref = None
        if still is not None:
            if int(still.number) == pno:
                still_ref = shared["ref_parent"]
            else:
                still_png = resolve_coverage_parent_png(scenes_dir, int(still.number))
                still_ref = {
                    "number": int(still.number),
                    "label": f"родитель #{int(still.number)}",
                    "image_url": _preview_url(still_png),
                }
        out[int(fr.number)] = {
            "ref_parent": still_ref,
            "group_character_refs": shared["group_character_refs"],
            "item_refs": shared["item_refs"],
        }
    return out


async def _entity_name_maps(session: AsyncSession, project_id: int) -> tuple[dict[str, str], dict[str, str]]:
    from app.models import Entity

    chars: dict[str, str] = {}
    items: dict[str, str] = {}
    try:
        ents = list(
            (await session.execute(select(Entity).where(Entity.project_id == project_id))).scalars().all()
        )
    except Exception:  # noqa: BLE001
        return chars, items
    for ent in ents:
        code = str(getattr(ent, "code", "") or "").strip()
        name = str(getattr(ent, "name", "") or "").strip()
        if not code:
            continue
        kind = str(getattr(ent, "type", "") or "")
        bucket = chars if kind == "character" else items if kind in {"prop", "item"} else None
        if bucket is None or not name:
            continue
        bucket[code] = name
        bucket[code.lower()] = name
    return chars, items


def _names_from_excel_cells(excel_by_frame: dict[int, dict[str, Any]]) -> dict[str, str]:
    names: dict[str, str] = {}
    for ex in excel_by_frame.values():
        for ref in ex.get("character_refs") or []:
            if not isinstance(ref, dict):
                continue
            rid = str(ref.get("id") or "").strip()
            if rid:
                names[rid.lower()] = str(ref.get("name") or rid)
    return names


def _character_name_map(xlsx_path: Path) -> dict[str, str]:
    try:
        chars = parse_persons_sheet(xlsx_path)
    except Exception:  # noqa: BLE001
        return {}
    return {c.id.lower(): (c.name or c.id) for c in chars if c.id}


def _merged_plan_ids(ws, col: int, rows: tuple[int, ...]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for ref_id in _parse_ref_ids(ws.cell(row=row, column=col).value):
            if ref_id not in seen:
                seen.add(ref_id)
                merged.append(ref_id)
    return merged


def _read_plan_excel_cells_uncached(
    xlsx_path: Path,
    *,
    chars_dir: Path,
) -> dict[int, dict[str, Any]]:
    """frame_number → {voiceover_excel, characters, character_refs}."""
    out: dict[int, dict[str, Any]] = {}
    if not xlsx_path.is_file():
        return out
    names = _character_name_map(xlsx_path)
    try:
        wb = load_workbook(filename=str(xlsx_path), data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: openpyxl {}: {}", xlsx_path, e)
        return out
    try:
        ws = _resolve_plan_sheet(wb)
        if ws is None:
            return out
        max_col = ws.max_column or 0
        for col in range(3, max_col + 1):
            voice = (_cell_text(ws, ROW_VOICEOVER_V8, col) or "").strip()
            person_ids = _merged_plan_ids(ws, col, _XLSX_ROWS_PERSONS)
            if not voice and not person_ids:
                continue
            frame_num = col - 2
            if frame_num < 1:
                continue
            character_refs: list[dict[str, str | None]] = []
            for ref_id in person_ids:
                image_path = _find_ref_file_any(chars_dir, ref_id)
                character_refs.append(
                    {
                        "id": ref_id,
                        "name": names.get(ref_id.lower(), ref_id),
                        "image_url": _preview_url(image_path),
                    }
                )
            out[frame_num] = {
                "characters": ", ".join(person_ids),
                "voiceover_excel": voice,
                "character_refs": character_refs,
            }
    finally:
        wb.close()
    return out


def _read_plan_excel_cells(
    xlsx_path: Path,
    *,
    chars_dir: Path,
) -> dict[int, dict[str, Any]]:
    return get_cached_plan_excel_cells(
        xlsx_path,
        loader=lambda p: _read_plan_excel_cells_uncached(p, chars_dir=chars_dir),
    )


def _scene_use_durations(
    scene_seconds: float | None,
    *,
    has_shot2: bool,
) -> tuple[float | None, float | None]:
    if scene_seconds is None or scene_seconds <= 0:
        return None, None
    if has_shot2:
        d1, d2 = split_voiceover_duration(scene_seconds)
        return d1, d2
    return round(float(scene_seconds), 3), None


@dataclass(frozen=True, slots=True)
class _FrameBoardSnapshot:
    """Снимок Frame до await/to_thread — без ORM lazy-load / MissingGreenlet."""

    id: int
    number: int
    uuid: str = ""
    voiceover_text: str = ""
    start_ts: float | None = None
    end_ts: float | None = None
    duration_seconds: float | None = None
    image_prompt: str = ""
    animation_prompt: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)


def _snapshot_frames(frames: list[Frame]) -> list[_FrameBoardSnapshot]:
    """Читает поля Frame в async greenlet ДО asyncio.to_thread / gather."""
    out: list[_FrameBoardSnapshot] = []
    for fr in frames:
        out.append(
            _FrameBoardSnapshot(
                id=int(fr.id),
                number=int(fr.number),
                uuid=str(fr.uuid or ""),
                voiceover_text=fr.voiceover_text or "",
                start_ts=float(fr.start_ts) if fr.start_ts is not None else None,
                end_ts=float(fr.end_ts) if fr.end_ts is not None else None,
                duration_seconds=(float(fr.duration_seconds) if fr.duration_seconds is not None else None),
                image_prompt=(fr.image_prompt or "").strip(),
                animation_prompt=(fr.animation_prompt or "").strip(),
                attrs=dict(fr.attrs or {}),
            )
        )
    return out


def _empty_prompt_row() -> dict[str, str]:
    return {
        "image_prompt_shot1": "",
        "image_prompt_shot2": "",
        "animation_prompt_shot1": "",
        "animation_prompt_shot2": "",
    }


def _prompts_from_frame_db(frames: list[_FrameBoardSnapshot]) -> dict[int, dict[str, str]]:
    out: dict[int, dict[str, str]] = {}
    for fr in frames:
        attrs = fr.attrs
        out[fr.number] = {
            "image_prompt_shot1": fr.image_prompt,
            "image_prompt_shot2": (attrs.get(SHOT2_PROMPT_ATTR) or "").strip(),
            "animation_prompt_shot1": fr.animation_prompt,
            "animation_prompt_shot2": (attrs.get(SHOT2_VIDEO_PROMPT_ATTR) or "").strip(),
        }
    return out


async def _overlay_active_prompt_versions(
    session: AsyncSession,
    frames: list[Frame],
) -> None:
    """Подтянуть активные версии промтов в Frame.* (для UI и same_prompt)."""
    from app.models import PromptVersion

    if not frames:
        return
    ids = [int(fr.id) for fr in frames]
    rows = (
        (
            await session.execute(
                select(PromptVersion).where(
                    PromptVersion.frame_id.in_(ids),
                    PromptVersion.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    by_frame: dict[int, dict[str, str]] = {}
    for pv in rows:
        text = (pv.text or "").strip()
        if not text:
            continue
        slot = by_frame.setdefault(int(pv.frame_id), {})
        if pv.kind == "img":
            slot["img"] = text
        elif pv.kind == "video":
            slot["video"] = text
    for fr in frames:
        slot = by_frame.get(int(fr.id)) or {}
        if slot.get("img"):
            fr.image_prompt = slot["img"]
        if slot.get("video"):
            fr.animation_prompt = slot["video"]


def _read_source_prompts_once(
    xlsx_path: Path,
    frames: list[_FrameBoardSnapshot],
) -> dict[int, dict[str, str]]:
    """Один openpyxl-проход: R45/R46/R48/R64 для всех кадров.

    frames — plain snapshots, не SQLAlchemy ORM (иначе MissingGreenlet в to_thread).
    """
    out = _prompts_from_frame_db(frames)
    if not frames or not xlsx_path.is_file():
        return out

    excel: dict[int, dict[str, str]] = {fr.number: _empty_prompt_row() for fr in frames}
    try:
        wb = load_workbook(filename=str(xlsx_path), data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: prompts openpyxl {}: {}", xlsx_path, e)
        return out
    try:
        ws = _resolve_plan_sheet(wb)
        if ws is not None:
            for fr in frames:
                col = plan_column_for_frame(fr.number)
                excel[fr.number] = {
                    "image_prompt_shot1": (_cell_text(ws, ROW_IMAGE_PROMPT_V8, col) or "").strip(),
                    "image_prompt_shot2": (_cell_text(ws, ROW_IMAGE_PROMPT_2_V8, col) or "").strip(),
                    "animation_prompt_shot1": (_cell_text(ws, ROW_VIDEO_PROMPT_V8, col) or "").strip(),
                    "animation_prompt_shot2": (_cell_text(ws, ROW_VIDEO_PROMPT_2_V8, col) or "").strip(),
                }
    finally:
        wb.close()

    # БД first, Excel — только запасной вид (не перетирает Frame.*).
    for fr in frames:
        attrs = fr.attrs
        cell = excel.get(fr.number) or {}
        img1 = fr.image_prompt or cell.get("image_prompt_shot1") or ""
        img2 = (attrs.get(SHOT2_PROMPT_ATTR) or "").strip() or (cell.get("image_prompt_shot2") or "")
        vid1 = fr.animation_prompt or cell.get("animation_prompt_shot1") or ""
        vid2 = (attrs.get(SHOT2_VIDEO_PROMPT_ATTR) or "").strip()
        if len(vid2) < MIN_SHOT2_VIDEO_PROMPT_LEN:
            vid2 = (cell.get("animation_prompt_shot2") or "").strip()
        out[fr.number] = {
            "image_prompt_shot1": img1,
            "image_prompt_shot2": img2,
            "animation_prompt_shot1": vid1,
            "animation_prompt_shot2": vid2,
        }
    return out


def _load_montage_xlsx_bundle(
    xlsx_path: Path,
    *,
    chars_dir: Path,
    frames: list[_FrameBoardSnapshot],
) -> tuple[
    dict[int, dict[str, Any]],
    dict[int, dict[str, str]],
    dict[int, Shot2ColumnInfo],
]:
    """Последовательно читает Excel в ОДНОМ worker-thread.

    Раньше три параллельных openpyxl на один project.xlsx → на Windows
    PermissionError / lock → API 500 → «Не удалось загрузить данные монтажа».

    На 150–200 кадрах каждый openpyxl ~30–40с. Промпты берём из БД, если
    они уже есть (≥85% кадров) — Excel только fallback (иначе GET >90с).
    """
    excel_by_frame: dict[int, dict[str, Any]] = {}
    prompts_by_frame = _prompts_from_frame_db(frames)
    shot2_by: dict[int, Shot2ColumnInfo] = {}

    if not xlsx_path.is_file():
        return excel_by_frame, prompts_by_frame, shot2_by

    try:
        excel_by_frame = _read_plan_excel_cells(xlsx_path, chars_dir=chars_dir)
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: plan excel {}: {}", xlsx_path, e)
        excel_by_frame = {}

    db_prompt_filled = sum(
        1
        for row in prompts_by_frame.values()
        if (row.get("image_prompt_shot1") or row.get("animation_prompt_shot1") or "").strip()
    )
    need_excel_prompts = db_prompt_filled < max(1, int(len(frames) * 0.85))
    if need_excel_prompts:
        try:
            frame_sig = ",".join(str(fr.number) for fr in frames)
            prompts_by_frame = get_cached_source_prompts(
                xlsx_path,
                frame_sig=frame_sig,
                loader=lambda: _read_source_prompts_once(xlsx_path, frames),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("montage_board: prompts excel {}: {}", xlsx_path, e)
    else:
        logger.debug(
            "montage_board: skip prompts excel (DB has {}/{} prompts)",
            db_prompt_filled,
            len(frames),
        )

    # shot2 excel (load_workbook без read_only, иногда 2 прохода) на 200 кадрах
    # легко >60с. has_shot2 на доске считаем по attrs/диску в build_montage_board.
    shot2_by = {}

    return excel_by_frame, prompts_by_frame, shot2_by


def _json_safe_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """Убираем из meta всё, что ломает JSONResponse."""
    import json

    try:
        return json.loads(json.dumps(meta, default=str))
    except Exception:  # noqa: BLE001
        return {
            "video_trims": {},
            "stale_videos": [],
            "highlights": [],
            "corrections": {},
            "pending_ops": [],
            "applied_at": None,
        }


def _first_text(*vals: Any) -> str:
    for val in vals:
        text = str(val or "").strip()
        if text:
            return text
    return ""


def _matching_kadry_item(frame: Any) -> dict[str, Any] | None:
    planned = planned_shots_from_attrs(frame)
    if not planned:
        return None
    shot_id = coverage_shot_id(frame)
    if shot_id:
        for item in planned:
            if str(item.get("id") or "").strip() == shot_id:
                return item
    if len(planned) == 1:
        return planned[0]
    return None


def _plan_for_frame(frame: Any) -> str:
    if is_coverage_leftover(frame):
        return ""
    attrs = getattr(frame, "attrs", None)
    src = attrs if isinstance(attrs, dict) else {}
    cs = src.get("camera_subdivide")
    cs = cs if isinstance(cs, dict) else {}
    found = _first_text(
        src.get("крупность"),
        cs.get("крупность"),
        cs.get("план"),
        cs.get("size"),
        src.get("shot01_size"),
    )
    if found:
        return found
    item = _matching_kadry_item(frame)
    if item:
        return _first_text(item.get("план"), item.get("plan"))
    return ""


def _action_for_frame(frame: Any, shot: int = 1) -> str:
    if is_coverage_leftover(frame):
        return ""
    attrs = getattr(frame, "attrs", None)
    src = attrs if isinstance(attrs, dict) else {}
    if shot == 2:
        found2 = _first_text(
            src.get("shot02_action"),
            src.get("действие_shot02"),
            src.get("действие_2"),
            src.get("action_2"),
        )
        if found2:
            return found2
        kadry = src.get("кадры")
        if isinstance(kadry, list):
            for k in kadry:
                if isinstance(k, dict):
                    sid = str(k.get("id") or k.get("shot_id") or "").lower()
                    if any(m in sid for m in ("02", "s2", "-2")):
                        act = _first_text(k.get("действие"), k.get("action"))
                        if act:
                            return act
            if len(kadry) > 1 and isinstance(kadry[1], dict):
                act = _first_text(kadry[1].get("действие"), kadry[1].get("action"))
                if act:
                    return act
    found = _first_text(src.get("shot01_action"), src.get("действие"))
    if found:
        return found
    item = _matching_kadry_item(frame)
    if item:
        found = _first_text(item.get("действие"), item.get("action"))
        if found:
            return found
    main = _first_text(src.get("главное_действие"), src.get("main_action"))
    if main and not looks_like_scene_chain(main):
        return main
    return ""


def _shot_kind_payload(
    frame: Any,
    frames: list[Any],
) -> tuple[str, int | None, str]:
    """parent | child | "" + номер родителя + id шота родителя."""
    cs = getattr(frame, "attrs", None) or {}
    cs = cs.get("camera_subdivide") if isinstance(cs, dict) else {}
    coverage_kind = str((cs or {}).get("coverage_kind") or "").strip().lower()
    # Явная роль «Родитель» на доске: без плана/детей shot_kind иначе "" —
    # кнопка не подсвечивается после клика.
    if coverage_kind == "parent" or parent_still_suppressed(frame):
        return "parent", None, coverage_shot_id(frame)
    if uses_parent_still(frame) and (is_shot_child(frame) or coverage_kind == "child"):
        parent = find_coverage_parent_frame(frames, frame)
        parent_number = (
            int(parent.number) if parent is not None and int(parent.number) != int(frame.number) else None
        )
        parent_id = coverage_parent_shot_id(frame) or (coverage_shot_id(parent) if parent is not None else "")
        return "child", parent_number, parent_id
    for other in frames:
        if int(other.number) == int(frame.number):
            continue
        other_parent = find_coverage_parent_frame(frames, other)
        if other_parent is not None and int(other_parent.number) == int(frame.number):
            return "parent", None, coverage_shot_id(frame)
    if (
        _plan_for_frame(frame)
        or _action_for_frame(frame)
        or kadry_are_scene_shots(planned_shots_from_attrs(frame))
    ):
        return "parent", None, coverage_shot_id(frame)
    return "", None, ""


def _template_for_frame(frame: Any) -> str:
    from app.services.montage_scene_editor import frame_template_id

    return frame_template_id(frame)


def _anchor_count_for_frame(frame: Any, frames: list[_FrameBoardSnapshot]) -> int:
    from app.services.montage_scene_editor import frame_bits_count

    return frame_bits_count(frames, frame)


def _shot_cs_kadry(frame: Any, *keys: str) -> str:
    if is_coverage_leftover(frame):
        return ""
    attrs = getattr(frame, "attrs", None)
    src = attrs if isinstance(attrs, dict) else {}
    cs = src.get("camera_subdivide")
    cs = cs if isinstance(cs, dict) else {}
    found = _first_text(*(cs.get(k) for k in keys), *(src.get(k) for k in keys))
    if found:
        return found
    item = _matching_kadry_item(frame)
    if item:
        return _first_text(*(item.get(k) for k in keys))
    return ""


def _empty_coverage_fields() -> dict[str, Any]:
    return {
        "shot_plan": "",
        "shot_action": "",
        "shot_kind": "",
        "shot_parent_number": None,
        "shot_parent_id": "",
        "shot_template": "",
        "shot_anchors": 0,
        "shot_anchor": "",
        "shot_anchor_change": "",
        "shot_anchor_main": False,
        "shot_anchor_found": False,
        "shot_anchor_rows": [],
        "anchor_can_add": False,
        "scene_anchor_rows": [],
        "vo_cell_full": "",
        "vo_span": None,
        "shot_angle": "",
        "shot_move": "",
        "shot_stitch": "",
        "shot_stitch_label": "",
        "scene_place": "",
        "scene_set": "",
        "scene_characters": "",
        "scene_lighting": "",
        "scene_id": "",
        "scene_no": "",
        "scene_props": "",
        "scene_accent": "",
        "scene_bg": "",
        "scene_sense": "",
        "scene_visual_type": "",
        "scene_feature": "",
        "scene_template_auto": "",
        "scene_action": "",
        "vo_scene_number": None,
        "vo_scene_size": 0,
        "shot_leftover": False,
    }


def _coverage_fields_for_frames(
    frames: list[_FrameBoardSnapshot],
    *,
    enabled: bool,
) -> dict[int, dict[str, Any]]:
    if not enabled:
        return {fr.number: _empty_coverage_fields() for fr in frames}
    from app.services.montage_scene_editor import (
        canonical_stitch,
        frame_board_scene_cell,
        scene_index,
        stitch_label,
    )

    out: dict[int, dict[str, Any]] = {}
    index = scene_index(frames)
    for fr in frames:
        kind, parent_number, parent_id = _shot_kind_payload(fr, frames)
        extra = frame_board_scene_cell(frames, fr, index=index)
        stitch = canonical_stitch(_shot_cs_kadry(fr, "переход", "тип_стыка", "stitch", "transition"))
        row = _empty_coverage_fields()
        row.update(extra)
        row.update(
            {
                "shot_plan": _plan_for_frame(fr),
                "shot_action": _action_for_frame(fr),
                "shot_kind": kind,
                "shot_parent_number": parent_number,
                "shot_parent_id": parent_id,
                "shot_template": _template_for_frame(fr),
                "shot_angle": _shot_cs_kadry(fr, "ракурс", "angle"),
                "shot_move": _shot_cs_kadry(fr, "движение", "move"),
                "shot_stitch": stitch,
                "shot_stitch_label": stitch_label(stitch),
            }
        )
        out[fr.number] = row
    return out


def _real_frame_aspect(scenes_dir: Path, rows: list[dict[str, Any]]) -> str | None:
    """Формат по первой готовой картинке: настройка проекта врёт после ручных
    загрузок, а доска рисует именно файл с диска."""
    from PIL import Image

    for row in rows:
        if not row.get("image_shot1_url"):
            continue
        png = find_shot1_image(scenes_dir, int(row["number"]))
        if not png:
            continue
        try:
            with Image.open(png) as im:
                w, h = im.size
        except Exception as e:  # noqa: BLE001 — битый файл не должен ронять доску
            logger.warning("montage_board: размер {}: {}", png, e)
            return None
        if w > 0 and h > 0:
            return f"{w}:{h}"
    return None


async def build_montage_board(
    session: AsyncSession,
    project: Project,
) -> dict[str, Any]:
    # Project scalars / data_dir — до любого await, пока ORM ещё hot в запросе.
    project_id = int(project.id)
    data_dir = project.data_dir
    try:
        from app.services.vibecode_catalog import resolve_node_media_settings

        frame_aspect = str(resolve_node_media_settings(project, node_type="images")["aspect_slug"] or "9:16")
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: aspect project {}: {}", project_id, e)
        frame_aspect = "9:16"
    try:
        board_meta = _json_safe_meta(public_board_meta(montage_meta(project)))
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: meta project {}: {}", project_id, e)
        board_meta = _json_safe_meta({})

    async def _load_frames() -> list[Frame]:
        # Архив прежнего разбиения по плану (attrs["источник"] == "pk_archived")
        # на доску не пускаем: сценарий живых кадров, а не 54 при 22.
        from app.services.db_v2 import frame_is_archived

        return [
            fr
            for fr in (
                (
                    await session.execute(
                        select(Frame)
                        .where(Frame.project_id == project_id)
                        .order_by(Frame.sort_key.asc(), Frame.number.asc())
                    )
                )
                .scalars()
                .all()
            )
            if not frame_is_archived(fr)
        ]

    frames_orm = await _load_frames()
    # Ручной перенос scenes/videos в новый проект: без Frame в БД доска пустая.
    # project.xlsx → sync; иначе создаём кадры по номерам файлов на диске.
    if not frames_orm:
        xlsx_boot = data_dir / "project.xlsx"
        if xlsx_boot.is_file():
            try:
                from app.services.chatgpt_xlsx import sync_project_xlsx

                await sync_project_xlsx(
                    session,
                    project,
                    xlsx_boot,
                    keep_fields=True,
                    update_frames_voiceover=True,
                )
                frames_orm = await _load_frames()
            except Exception as e:  # noqa: BLE001
                logger.warning("montage_board: xlsx bootstrap project {}: {}", project_id, e)
    try:
        from app.services.ensure_frames_from_disk import ensure_frames_from_disk_media

        created = await ensure_frames_from_disk_media(session, project)
        if created:
            frames_orm = await _load_frames()
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: disk frames bootstrap project {}: {}", project_id, e)

    try:
        from app.services.frame_timeline_sync import sync_frame_timestamps_for_board

        sync_info = await sync_frame_timestamps_for_board(session, project, frames_orm)
        if sync_info.get("updated"):
            frames_orm = await _load_frames()
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: frame_timeline_sync project {}: {}", project_id, e)

    # Активные prompt_versions (DB v2) перекрывают Frame.* перед снимком для UI.
    try:
        await _overlay_active_prompt_versions(session, frames_orm)
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: prompt_versions overlay project {}: {}", project_id, e)

    # ORM только здесь; дальше — plain snapshots (to_thread не трогает Session).
    frames = _snapshot_frames(frames_orm)
    # Сводка сцены живёт в монтаже, не в отдельном меню: поля считаем всегда.
    coverage_by_number = _coverage_fields_for_frames(frames, enabled=True)
    show_coverage_rows = True

    entity_char_names, entity_item_names = await _entity_name_maps(session, project_id)

    xlsx_path = data_dir / "project.xlsx"
    chars_dir = data_dir / "characters"
    # Один thread, последовательные openpyxl — без Windows file lock.
    excel_by_frame, prompts_by_frame, shot2_by = await asyncio.to_thread(
        _load_montage_xlsx_bundle,
        xlsx_path,
        chars_dir=chars_dir,
        frames=frames,
    )
    scenes_dir = data_dir / "scenes"
    videos_dir = data_dir / "videos"
    items_dir = data_dir / "items"
    excel_char_names = _names_from_excel_cells(excel_by_frame)
    group_refs_by_number = _group_refs_for_frames(
        frames,
        scenes_dir=scenes_dir,
        chars_dir=chars_dir,
        items_dir=items_dir,
        excel_by_frame=excel_by_frame,
        char_names={**excel_char_names, **entity_char_names},
        item_names=entity_item_names,
    )

    frame_videos: list[tuple[_FrameBoardSnapshot, Path | None, Path | None, dict, bool, bool]] = []
    all_vid_paths: list[Path | None] = []
    for fr in frames:
        ex = excel_by_frame.get(fr.number, {})
        vid1 = _find_shot1_video(videos_dir, fr.number)
        vid2 = _find_shot2_video(videos_dir, fr.number)
        img2_quick = find_shot2_image(scenes_dir, fr.number)
        shot2_info = shot2_by.get(fr.number)
        attrs = fr.attrs or {}
        has_shot2 = bool(
            (shot2_info is not None and shot2_info.has_shot2)
            or (attrs.get(SHOT2_PROMPT_ATTR) or "").strip()
            or (attrs.get(SHOT2_VIDEO_PROMPT_ATTR) or "").strip()
            or img2_quick is not None
            or (vid2 is not None and vid2.is_file())
        )
        has_shot2_video = has_shot2 and vid2 is not None and vid2.is_file()
        frame_videos.append((fr, vid1, vid2, ex, has_shot2, has_shot2_video))
        all_vid_paths.extend([vid1, vid2])

    try:
        durations = await probe_video_durations_parallel(all_vid_paths)
    except Exception as e:  # noqa: BLE001
        logger.warning("montage_board: ffprobe project {}: {}", project_id, e)
        durations = [None] * len(all_vid_paths)
    dur_iter = iter(durations)

    lit_locations: dict[str, Path] = {}
    try:
        from app.services.plan_cinema.light_images import current_lit_locations

        lit_locations, _profiled = current_lit_locations(project)
    except Exception as e:  # noqa: BLE001 — keep base previews if light data is unavailable
        logger.warning("montage_board: lit locations project {}: {}", project_id, e)

    rows: list[dict[str, Any]] = []
    backgrounds_dir = data_dir / "backgrounds"
    for fr, vid1, vid2, ex, has_shot2, has_shot2_video in frame_videos:
        img1 = find_shot1_image(scenes_dir, fr.number)
        img2 = find_shot2_image(scenes_dir, fr.number)
        img_parent = find_parent_still_image(scenes_dir, fr.number)
        if img1 is None or img2 is None or img_parent is None:
            plan_img1, plan_img2, plan_img_parent = _plan_shot_stills(data_dir, fr)
            img1 = img1 or plan_img1
            img2 = img2 or plan_img2
            img_parent = img_parent or plan_img_parent
        scene_seconds = (
            fr.duration_seconds if fr.duration_seconds is not None and fr.duration_seconds > 0 else None
        )
        shot1_use, shot2_use = _scene_use_durations(scene_seconds, has_shot2=has_shot2_video)
        vid1_dur = next(dur_iter)
        vid2_dur = next(dur_iter)
        vo_start = fr.start_ts
        vo_end = fr.end_ts
        shot1_timeline_start = vo_start
        shot1_timeline_end = (
            round(vo_start + shot1_use, 3) if vo_start is not None and shot1_use is not None else None
        )
        shot2_timeline_start = shot1_timeline_end
        shot2_timeline_end = vo_end if has_shot2 else None
        prompts = prompts_by_frame.get(fr.number) or {}
        coverage = coverage_by_number.get(fr.number) or _empty_coverage_fields()
        group_refs = group_refs_by_number.get(fr.number) or {
            "ref_parent": None,
            "group_character_refs": [],
            "item_refs": [],
        }
        attrs = fr.attrs or {}
        # Персонажи/предметы кадра: excel-колонка «персонажи» + attrs кадра
        # (`персонажи`/`предметы` из плана). refs собираем здесь же — тогда
        # миниатюры рефов на доске не зависят от заполненности листа «план».
        char_ids = _merge_ref_ids(
            _parse_ref_ids(ex.get("characters") or ""),
            _person_ids_from_attrs(attrs),
        )
        character_refs = _character_refs_for_ids(
            char_ids,
            chars_dir=chars_dir,
            names={**excel_char_names, **entity_char_names},
        )
        item_ids, item_seed_names = _item_ids_from_attrs(attrs)
        item_refs = _character_refs_for_ids(
            _merge_ref_ids(item_ids, list(ex.get("item_ids") or [])),
            chars_dir=items_dir,
            names={**entity_item_names, **item_seed_names},
        )
        if not item_refs:
            item_refs = list(group_refs.get("item_refs") or [])
        # Фон кадра: код `f01` из attrs кадра, иначе из сцены (`scene_bg`).
        bg_raw = attrs.get("фон") or attrs.get("background") or attrs.get("bg") or ""
        if isinstance(bg_raw, (list, tuple)):
            bg_raw = bg_raw[0] if bg_raw else ""
        bg_code = str(bg_raw or coverage.get("scene_bg") or "").strip()
        background_ref: dict[str, Any] | None = None
        if bg_code:
            bg_path = backgrounds_dir / f"{bg_code}.png"
            background_ref = {
                "id": bg_code,
                "code": bg_code,
                "name": bg_code,
                "image_url": _preview_url(bg_path),
            }

        rows.append(
            {
                "frame_id": fr.id,
                "number": fr.number,
                "voiceover_text": fr.voiceover_text,
                "voiceover_excel": ex.get("voiceover_excel") or "",
                "characters": ", ".join(char_ids) or (ex.get("characters") or ""),
                "character_refs": character_refs,
                "background_ref": background_ref,
                "start_ts": fr.start_ts,
                "end_ts": fr.end_ts,
                "duration_seconds": fr.duration_seconds,
                "has_shot2": has_shot2,
                "shot1_use_seconds": shot1_use,
                "shot2_use_seconds": shot2_use,
                "shot1_timeline_start": shot1_timeline_start,
                "shot1_timeline_end": shot1_timeline_end,
                "shot2_timeline_start": shot2_timeline_start,
                "shot2_timeline_end": shot2_timeline_end,
                "video_shot1_duration": vid1_dur,
                "video_shot2_duration": vid2_dur,
                "image_shot1_url": _preview_url(img1),
                "image_shot2_url": _preview_url(img2),
                "image_parent_url": _preview_url(img_parent),
                "video_shot1_url": _preview_url(vid1),
                "video_shot2_url": _preview_url(vid2),
                "image_prompt_shot1": prompts.get("image_prompt_shot1") or "",
                "image_prompt_shot2": prompts.get("image_prompt_shot2") or "",
                "animation_prompt_shot1": prompts.get("animation_prompt_shot1") or "",
                "animation_prompt_shot2": prompts.get("animation_prompt_shot2") or "",
                "plan_column": plan_column_for_frame(fr.number),
                **(coverage_by_number.get(fr.number) or _empty_coverage_fields()),
                **(
                    group_refs_by_number.get(fr.number)
                    or {
                        "ref_parent": None,
                        "group_character_refs": [],
                        "item_refs": [],
                    }
                ),
                "manual_refs": manual_refs_for_board(data_dir, fr),
                "hidden_refs": hidden_ref_ids(fr),
                "planned_shots": _planned_shots_payload(
                    fr,
                    data_dir=data_dir,
                    chars_dir=chars_dir,
                    items_dir=items_dir,
                    backgrounds_dir=backgrounds_dir,
                    char_names={**excel_char_names, **entity_char_names},
                    item_names=entity_item_names,
                    lit_locations=lit_locations,
                ),
            }
        )

    for row in rows:
        row["used_refs"] = _merge_used_refs(row.get("planned_shots") or [])

    from app.services.shot_templates import template_choices_for_ui

    shots_total = sum(len(row.get("planned_shots") or []) for row in rows)

    return {
        "frames": rows,
        "frame_count": len(rows),
        "shots_total": shots_total,
        "board_columns": 1 + shots_total,
        "meta": board_meta,
        "frame_aspect": _real_frame_aspect(scenes_dir, rows) or frame_aspect,
        "show_coverage_rows": show_coverage_rows,
        "coverage_plan_choices": list(COVERAGE_PLAN_CHOICES),
        "coverage_angle_choices": list(COVERAGE_ANGLE_CHOICES),
        "coverage_move_choices": list(COVERAGE_MOVE_CHOICES),
        "coverage_light_choices": list(COVERAGE_LIGHT_CHOICES),
        "coverage_visual_type_choices": list(COVERAGE_VISUAL_TYPE_CHOICES),
        "coverage_stitch_choices": stitch_choices_for_ui(),
        "coverage_template_choices": template_choices_for_ui(),
        "ref_kind_choices": [{"id": kind, "label": label} for kind, label in REF_KINDS.items()],
    }
