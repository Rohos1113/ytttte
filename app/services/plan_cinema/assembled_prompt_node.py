"""Publish supplied shot facts; semantically rewrite only oversized image bodies."""
from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.services.plan_cinema.direct_prompt_node import _METADATA_TEMPLATE, LIMIT
from app.services.plan_cinema.direct_shot_images import compile_cards, location_reference
from app.services.plan_cinema.direct_shot_prompts import source_fingerprint
from app.services.plan_cinema.location_prompt_view import location_view_text
from app.services.plan_cinema.prompt_blocks import prompt_body, prompt_suffix
from app.services.plan_cinema.reference_chain import build_scene_chain


def _plain(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, (list, tuple)):
        return "; ".join(str(item) for item in value if str(item).strip())
    if isinstance(value, Mapping):
        return "; ".join(f"{key}: {val}" for key, val in value.items())
    return re.sub(r"\s+", " ", str(value)).strip()


def _quoted(value: Any) -> str:
    text = _plain(value)
    return f"«{text}»" if text else "—"


def _tokens(text: Any) -> list[str]:
    words = re.findall(r"[a-zа-яё0-9]{4,}", _plain(text).lower().replace("ё", "е"))
    stop = {"было", "стало", "этом", "этот", "кадре", "кадр", "прошлом", "прошлый", "который", "около", "между"}
    return [word for word in words if word not in stop]


def _changes_match_previous(changes: list[Any], prev_state: Mapping[str, Any] | None) -> bool:
    """Проверить, что «было» из changes действительно про прошлый кадр-референс."""
    if not isinstance(prev_state, Mapping):
        return False
    raw_data = prev_state.get("shot_data")
    prev_data: Mapping[str, Any] = raw_data if isinstance(raw_data, Mapping) else prev_state
    prev_text = _plain(
        " ".join(
            _plain(prev_data.get(key))
            for key in ("кто_где", "позы", "эмоции", "предметы_в_кадре", "внешность_в_кадре", "эффекты")
        )
    ).lower().replace("ё", "е")
    checked = 0
    for change in changes:
        if not isinstance(change, Mapping):
            continue
        if str(change.get("field") or "") not in {"zone", "pose", "facing", "appearance", "holding"}:
            continue
        before = change.get("from")
        if before is None or isinstance(before, bool):
            continue
        words = _tokens(before)
        if not words:
            continue
        checked += 1
        hits = sum(1 for word in words if word[:5] in prev_text)
        if hits < max(1, int(len(words) * 0.5)):
            return False
    return checked > 0


def _change_bullets(changes: list[Any]) -> list[str]:
    fields = {
        "zone": "место",
        "pose": "поза",
        "facing": "направление",
        "appearance": "внешность",
        "visible": "видимость",
        "holding": "что держит",
        "door": "дверь",
    }
    out: list[str] = []
    for change in changes:
        if not isinstance(change, Mapping):
            continue
        entity = str(change.get("entity") or "—")
        field = fields.get(str(change.get("field") or ""), str(change.get("field") or "изменение"))
        code = f"{entity}, {field}"
        before, after = change.get("from"), change.get("to")
        parts = [f"было в прошлом кадре {_quoted(before)}", f"стало в этом кадре {_quoted(after)}"]
        if change.get("action"):
            parts.append(f"действие: {str(change['action']).strip()}")
        out.append("- " + code + ": " + "; ".join(parts))
    return out


def _actual_change_lines(prev_state: Mapping[str, Any] | None, state: Mapping[str, Any]) -> list[str]:
    """Фактическое «было → стало», если changes не сходятся с прошлым рефом.

    Только камера и видимые в этом кадре персонажи, чтобы не втащить в промт
    коды людей вне рамки из прошлого кадра.
    """
    prev_state = prev_state if isinstance(prev_state, Mapping) else {}
    raw_prev_data = prev_state.get("shot_data")
    prev_data: Mapping[str, Any] = raw_prev_data if isinstance(raw_prev_data, Mapping) else {}
    raw_cur_data = state.get("shot_data")
    cur_data: Mapping[str, Any] = raw_cur_data if isinstance(raw_cur_data, Mapping) else {}
    out: list[str] = []
    raw_prev_cam = prev_data.get("камера")
    prev_cam: Mapping[str, Any] = raw_prev_cam if isinstance(raw_prev_cam, Mapping) else {}
    raw_cur_cam = cur_data.get("камера")
    cur_cam: Mapping[str, Any] = raw_cur_cam if isinstance(raw_cur_cam, Mapping) else {}
    for key, label in (("план", "План"), ("ракурс", "Ракурс")):
        before, after = prev_cam.get(key), cur_cam.get(key)
        if _plain(before) == _plain(after):
            continue
        out.append(f"- {label}: было в прошлом кадре {_quoted(before)}; стало в этом кадре {_quoted(after)}")
    for person in state.get("visible_characters") or []:
        if not isinstance(person, Mapping):
            continue
        code = str(person.get("code") or "").strip()
        if not code:
            continue
        for key, label in (("кто_где", "положение"), ("позы", "поза"), ("эмоции", "эмоции")):
            before = _entity_fact(prev_data.get(key), code)
            after = _entity_fact(cur_data.get(key), code)
            if before == after:
                continue
            out.append(f"- {code}, {label}: было в прошлом кадре {_quoted(before)}; стало в этом кадре {_quoted(after)}")
    return out or ["Изменений относительно прошлого кадра нет."]


def _changes_block(
    card: Mapping[str, Any],
    state: Mapping[str, Any],
    previous: Mapping[str, Any] | None,
    previous_state: Mapping[str, Any] | None,
) -> list[str]:
    if not isinstance(previous, Mapping) or not str(previous.get("name") or "").strip():
        return []
    own_start = str(previous.get("shot_id") or "") == str(card.get("id") or "")
    lines = [
        f"ЧТО ИЗМЕНИЛОСЬ ОТНОСИТЕЛЬНО ПРОШЛОГО КАДРА ({previous['name']})",
        "Было в прошлом кадре → стало в этом кадре:",
    ]
    if own_start:
        changes = (card.get("съемка") or {}).get("изменения") or {}
        labels = (("план", "План"), ("ракурс", "Ракурс"), ("видимые", "Видимые"))
        for key, label in labels:
            if isinstance(changes, Mapping) and changes.get(key):
                lines.append(f"- {label}: {changes[key]}")
        if len(lines) == 2:
            lines.append("Изменений относительно прошлого кадра нет.")
        return lines
    changes = (card.get("пространство") or {}).get("changes") or []
    if changes and (previous_state is None or _changes_match_previous(changes, previous_state)):
        lines.extend(_change_bullets(changes))
        return lines
    if changes and previous_state is None:
        bullets = _change_bullets(changes)
        if bullets:
            lines.extend(bullets)
            return lines
    lines.extend(_actual_change_lines(previous_state, state))
    return lines


def _orientation_sides(orientation: str) -> str:
    upper = re.search(r"На верхнем изображении взгляд направлен на ([^:.;]+)", orientation)
    lower = re.search(r"На нижнем изображении взгляд направлен на ([^:.;]+)", orientation)
    if not (upper and lower):
        return ""
    return (
        "Стороны света: верхнее изображение — вид на "
        + upper.group(1).strip()
        + "; нижнее — вид на "
        + lower.group(1).strip()
        + "."
    )


def _entity_fact(text: Any, code: str) -> str:
    raw = str(text or "").strip()
    if not raw or not code:
        return ""
    pattern = rf"(?<![\w-]){re.escape(code)}(?![\w-])"
    match = re.search(
        pattern + r"\s*\)?\s*(?:[:—–-])\s*(.*?)(?=(?:[;\n]+\s*[^;\n]{0,90}\bc\d{2,}\b)|$)",
        raw,
        re.S,
    )
    if not match:
        return ""
    value = re.sub(r"\s+", " ", match.group(1)).strip().strip("; ")
    return value.rstrip(".")


def _previous_role(chain: Mapping[str, Any], previous: Mapping[str, Any], card: Mapping[str, Any]) -> str:
    self_start = str(previous.get("shot_id") or "") == str(card.get("id") or "") and previous.get("phase") == "start"
    if chain.get("start_fixed") is True:
        return "старт этого шота; прошлый кадр той же стороны"
    if chain.get("relation") == "opposite":
        return (
            "старт этого шота; обратная сторона оси (±180°), фон не копировать"
            if self_start
            else "прошлый кадр той же сцены с обратной стороны оси (±180°), фон не копировать"
        )
    return "прошлый кадр той же стороны"


def _build_reference_descriptions(
    card: Mapping[str, Any],
    state: Mapping[str, Any],
    characters: Mapping[str, Any] | None,
    props: Mapping[str, Any] | None,
    previous: Mapping[str, Any] | None,
    previous_state: Mapping[str, Any] | None,
    orientation: str,
) -> list[str]:
    characters = characters if isinstance(characters, Mapping) else {}
    props = props if isinstance(props, Mapping) else {}
    raw_visible = state.get("visible_characters")
    visible: list[Any] = raw_visible if isinstance(raw_visible, list) else []
    out: list[str] = []
    location = "Image 1 — локация целиком: полный исходный лист"
    upper = re.search(r"На верхнем изображении взгляд направлен на ([^:.;]+)", orientation)
    lower = re.search(r"На нижнем изображении взгляд направлен на ([^:.;]+)", orientation)
    if upper and lower:
        location += f"; верхнее изображение — вид на {upper.group(1).strip()}, нижнее — вид на {lower.group(1).strip()}"
    location += "; не камера/кадрирование."
    out.append(location)
    index = 2
    for person in visible:
        if not isinstance(person, Mapping):
            continue
        code = str(person.get("code") or "").strip()
        if not code:
            continue
        raw_character = characters.get(code)
        character: Mapping[str, Any] = raw_character if isinstance(raw_character, Mapping) else {}
        name = str(character.get("имя") or code)
        bits: list[str] = []
        look = str(character.get("внешность") or "").strip().rstrip(".")
        clothes = str(character.get("одежда") or "").strip().rstrip(".")
        size = str(character.get("размер") or "").strip()
        if look:
            bits.append(f"внешность — {look}")
        if clothes:
            bits.append(f"одежда — {clothes}")
        if size:
            bits.append(f"высота {size}")
        desc = f"Image {index} — внешность {code} «{name}»"
        desc += (": " + "; ".join(bits) + ".") if bits else "."
        out.append(desc)
        index += 1
    seen_items: list[str] = []
    for code in card.get("предметы") or []:
        item_code = str(code or "").strip()
        if item_code and item_code not in seen_items:
            seen_items.append(item_code)
    for item_code in seen_items:
        raw_item = props.get(item_code)
        item: Mapping[str, Any] = raw_item if isinstance(raw_item, Mapping) else {}
        name = str(item.get("имя") or item_code)
        description = str(item.get("описание") or "").strip().rstrip(".")
        desc = f"Image {index} — предмет {item_code} «{name}»"
        desc += (f": {description}." if description else ".")
        out.append(desc)
        index += 1
    if isinstance(previous, Mapping) and str(previous.get("name") or "").strip():
        raw_data = state.get("shot_data")
        data: Mapping[str, Any] = raw_data if isinstance(raw_data, Mapping) else {}
        raw_chain = data.get("reference_chain")
        chain: Mapping[str, Any] = raw_chain if isinstance(raw_chain, Mapping) else {}
        role = _previous_role(chain, previous, card)
        prev_data = previous_state.get("shot_data") if isinstance(previous_state, Mapping) else {}
        prev_data = prev_data if isinstance(prev_data, Mapping) else {}
        summary: list[str] = []
        for person in visible:
            if not isinstance(person, Mapping):
                continue
            code = str(person.get("code") or "").strip()
            if not code:
                continue
            raw_character = characters.get(code)
            prev_character: Mapping[str, Any] = raw_character if isinstance(raw_character, Mapping) else {}
            name = str(prev_character.get("имя") or code)
            who = _entity_fact(prev_data.get("кто_где"), code)
            pose = _entity_fact(prev_data.get("позы"), code)
            bits = [f"положение: {who}"] if who else []
            if pose:
                bits.append(f"поза: {pose}")
            if bits:
                summary.append(f"{code} «{name}» — " + "; ".join(bits))
        desc = f"Image {index} — прошлый кадр {previous['name']} ({role})"
        desc += (": " + "; ".join(summary) + ".") if summary else ": использовать как прошлое положение, позу и предметы."
        out.append(desc)
    return out


def _phase_prompt(
    card: dict[str, Any],
    state: dict[str, Any],
    *,
    phase: str,
    pair: bool,
    characters: Mapping[str, Any] | None = None,
    props: Mapping[str, Any] | None = None,
    previous_state: Mapping[str, Any] | None = None,
    enforce_length: bool = True,
) -> str:
    data = state.get("shot_data") or {}
    source = data.get("source_context") or {}
    camera = data.get("камера") or source.get("камера") or {}
    direction = str(camera.get("направление") or "").strip()
    orientation = str(data.get("ориентация_локации") or "").strip()
    if not orientation:
        orientation = location_view_text(state.get("location") or {}, camera, compact=True)
    if not orientation:
        location = state.get("location") or {}
        if location.get("passport_only") or location.get("ready") is False:
            parts = ["ОРИЕНТАЦИЯ ЗОНЫ. Референс этой зоны ещё не отрендерен; "
                     "использовать описание зоны и камеру шота."]
            zone_desc = str(location.get("description") or "").strip()
            if zone_desc:
                parts.append("Что видно в зоне: " + zone_desc)
            raw_direction = str(camera.get("направление") or "").strip()
            if raw_direction:
                parts.append("Направление камеры этого кадра из Шота: " + raw_direction)
            orientation = " ".join(parts)
    if not orientation:
        raise ValueError(f"{card.get('id')} {phase}: нет подтверждённой ориентации референса локации")
    if direction:
        orientation = orientation.replace(" Направление камеры этого кадра из Шота: " + direction, "")

    raw_chain = data.get("reference_chain")
    chain: Mapping[str, Any] = raw_chain if isinstance(raw_chain, Mapping) else {}
    raw_previous = chain.get("previous")
    previous = raw_previous if isinstance(raw_previous, Mapping) else None
    visible = state.get("visible_characters") or []
    characters = characters if isinstance(characters, Mapping) else {}
    props = props if isinstance(props, Mapping) else {}
    phase_label = {"start": "НАЧАЛО", "end": "КОНЕЦ"}[phase] if pair else "ОДНА КАРТИНКА"
    action = str(data.get("действие") or "").strip() or str(card.get("действие") or "").strip()
    lines = [f"ШОТ {card['id']} — {phase_label}. Один неподвижный кадр."]
    if action:
        lines += ["", "ДЕЙСТВИЕ", action]
    changes = _changes_block(card, state, previous, previous_state)
    if changes:
        lines += [""] + changes

    lines += ["", "ПЛАН И РАКУРС"]
    if camera.get("план"):
        lines.append(f"План: {camera['план']}")
    angles = camera.get("ракурс")
    if isinstance(angles, Mapping):
        lines += [f"Ракурс, {key}: {angles[key]}" for key in ("горизонтальный", "вертикальный", "показ") if angles.get(key)]
    elif str(angles or "").strip():
        lines.append("Ракурс: " + str(angles).strip())
    for key, label in (("точка", "Точка"), ("высота", "Высота"), ("фокус", "Фокус")):
        if camera.get(key):
            lines.append(f"{label}: {camera[key]}")
    task = data.get("задача") or source.get("задача")
    if task:
        lines.append(f"Задача: {task}")
    if direction:
        lines.extend((
            "Направление камеры и видимое окружение (ближние края и диагонали, дальние предметы, глубина, перекрытия и границы кадра):",
            direction,
        ))

    lines += ["", "ПЕРСОНАЖИ В КАДРЕ"]
    if visible:
        for person in visible:
            if not isinstance(person, Mapping):
                continue
            code = str(person.get("code") or "").strip()
            raw_character = characters.get(code)
            character: Mapping[str, Any] = raw_character if isinstance(raw_character, Mapping) else {}
            name = str(character.get("имя") or "имя не задано")
            lines.append(f"{code} — {name}")
            size = str(character.get("размер") or "").strip()
            lines.append(f"Высота персонажа: {size or 'не задана'}")
            look = str(character.get("внешность") or "").strip()
            if look:
                lines.append(f"Внешность: {look}")
            clothes = str(character.get("одежда") or "").strip()
            if clothes:
                lines.append(f"Одежда: {clothes}")
            lines.append(f"Положение объекта на экране: {person.get('position')}")
            lines.append(f"В кадре видно: {person.get('visibility')}")
        for key, label in (("кто_где", "Положение в локации"), ("позы", "Позы"), ("эмоции", "Эмоции")):
            if data.get(key):
                lines.append(f"{label}: {data[key]}")
    else:
        lines.append("Персонажей в кадре нет.")
        if data.get("кто_где"):
            lines.append(f"Положение в локации: {data['кто_где']}")

    appearance = data.get("внешность_в_кадре") or []
    if isinstance(appearance, list) and appearance:
        lines.append("Внешность и состояние в кадре:")
        lines.extend(str(item) for item in appearance if str(item).strip())
    objects = data.get("предметы_в_кадре") or []
    if isinstance(objects, list) and objects:
        lines.append("Предметы в кадре:")
        lines.extend(str(item) for item in objects if str(item).strip())
    effects = data.get("эффекты") or []
    if isinstance(effects, list) and effects:
        lines.append("Эффекты в кадре:")
        lines.extend(str(effect) for effect in effects if str(effect).strip())

    location_lines = ["ЛОКАЦИЯ И ОРИЕНТАЦИЯ", "Исходная локация: Image 1 — полный исходный референс."]
    sides = _orientation_sides(orientation)
    if sides:
        location_lines.append(sides)
    location_lines.append(orientation)
    state["location_block"] = "\n".join(location_lines)

    state["reference_descriptions"] = _build_reference_descriptions(
        card, state, characters, props, previous, previous_state, orientation
    )
    suffix = prompt_suffix(state, card)
    lines.append(suffix)
    prompt = "\n".join(dict.fromkeys(lines))
    if enforce_length and len(prompt) > LIMIT:
        raise ValueError(f"{card['id']} {phase}: промпт {len(prompt)} > {LIMIT}; данные не обрезаны")
    return prompt


def _previous_state_for(
    card: Mapping[str, Any],
    contract: Mapping[str, Any],
    phase: str,
    previous_states: Mapping[tuple[str, str], Any] | None,
) -> Mapping[str, Any] | None:
    state = contract.get(phase)
    data = state.get("shot_data") if isinstance(state, Mapping) else None
    chain = data.get("reference_chain") if isinstance(data, Mapping) else None
    previous = chain.get("previous") if isinstance(chain, Mapping) else None
    if not isinstance(previous, Mapping) or not str(previous.get("name") or "").strip():
        return None
    if str(previous.get("shot_id") or "") == str(card.get("id") or ""):
        start = contract.get("start")
        return start if isinstance(start, Mapping) else None
    key = (str(previous.get("shot_id") or ""), str(previous.get("phase") or "start"))
    if isinstance(previous_states, Mapping):
        found = previous_states.get(key)
        if isinstance(found, Mapping):
            return found
    return None


def assemble_card(
    card: dict[str, Any],
    original: dict[str, Any],
    *,
    characters: Mapping[str, Any] | None = None,
    props: Mapping[str, Any] | None = None,
    previous_states: Mapping[tuple[str, str], Any] | None = None,
    enforce_length: bool = True,
) -> dict[str, Any]:
    result = copy.deepcopy(card)
    contract = result["image_prompt"]
    mode = (original.get("съемка") or {}).get("точность")
    pair = mode == "старт/конец" or (mode is None and isinstance(contract.get("end"), dict))
    if not isinstance(contract.get("start"), dict) or (pair and not isinstance(contract.get("end"), dict)):
        raise ValueError(f"{card.get('id')}: отсутствуют данные требуемой фазы")
    if not pair:
        contract["end"] = None
    contract["image_selection"] = {"kind": "pair" if pair else "frame", "source_phase": "both" if pair else "start"}
    for phase, field in (("start", "промт_картинки"), ("end", "промт_картинки_конец")):
        state = contract.get(phase)
        if state is None:
            result[field] = ""
            continue
        previous_state = _previous_state_for(card, contract, phase, previous_states)
        prompt = _phase_prompt(
            card,
            state,
            phase=phase,
            pair=pair,
            characters=characters,
            props=props,
            previous_state=previous_state,
            enforce_length=enforce_length,
        )
        state["prompt"] = prompt
        state["required_text"] = [line for line in prompt.splitlines() if line.strip()]
        result[field] = prompt
    contract.update(source_mode="shots_direct_assembled_v1", reference_chain_version=1, prompt_author="code")
    return result


def _accepted_unchanged(
    original: dict[str, Any],
    compiled: dict[str, Any],
    node_key: str,
    *,
    characters: Mapping[str, Any] | None = None,
    props: Mapping[str, Any] | None = None,
    previous_states: Mapping[tuple[str, str], Any] | None = None,
) -> bool:
    """Reuse only complete outputs still bound to the current source and facts."""
    from app.services.plan_cinema.prompt_shortening import verified_shortening

    old = original.get("image_prompt") or {}
    new = compiled.get("image_prompt") or {}
    if (old.get("source_mode") != "shots_direct_assembled_v1" or old.get("status") != "ready"
            or not new.get("source_fingerprint") or old.get("source_fingerprint") != new.get("source_fingerprint")
            or old.get("prompt_node", node_key) != node_key):
        return False
    fresh = assemble_card(
        compiled,
        original,
        characters=characters,
        props=props,
        previous_states=previous_states,
        enforce_length=False,
    )
    expected = fresh["image_prompt"]
    if (old.get("image_selection") != expected.get("image_selection")
            or old.get("reference_chain_version") != expected.get("reference_chain_version")):
        return False
    for phase, field in (("start", "промт_картинки"), ("end", "промт_картинки_конец")):
        state, current = old.get(phase), expected.get(phase)
        if current is None:
            if state is not None or original.get(field):
                return False
            continue
        if not isinstance(state, dict):
            return False
        prompt = original.get(field)
        if not isinstance(prompt, str) or not prompt or len(prompt) > LIMIT or state.get("prompt") != prompt:
            return False
        for key in ("shot_data", "visible_characters", "location"):
            if state.get(key) != current.get(key):
                return False
        if prompt == fresh[field] and state.get("required_text") == current.get("required_text"):
            continue
        if prompt_body(prompt, state, original) is None:
            return False
        body = prompt_body(fresh[field], current, compiled)
        if (body is None or state.get("required_text") != [line for line in body.splitlines() if line.strip()]
                or not verified_shortening(old, phase, state)):
            return False
    return True


async def run_prompts(session: Any, project: Any, *, node_key: str) -> Any:
    from sqlalchemy import select

    from app.models import Frame
    from app.services.node_progress import accept_root, begin_roots
    from app.services.plan_cinema import apply, nodes
    from app.services.plan_cinema.locations_render import load_locations
    from app.services.plan_cinema.scene_scope import select_scenes, selected_scene_numbers

    scenes = select_scenes(await apply.load_scenes(session, project), selected_scene_numbers(project, node_key))
    characters = await apply.load_characters(session, project)
    props = await apply.load_props(session, project)
    locations = await load_locations(session, project)
    progress_total = sum(
        1
        for frame in scenes
        for card in ((frame.attrs or {}).get("кадры") or [])
        if card.get("активен") is not False
    )
    if progress_total:
        begin_roots(progress_total)

    prepared = []
    skipped_ids: list[Any] = []

    def accept_frame_progress(frame: Any, original: dict[str, Any]) -> None:
        for card in (original.get("кадры") or []):
            if card.get("активен") is not False:
                accept_root(f"shot:{frame.id}:{card.get('id')}")

    for frame in scenes:
        original = copy.deepcopy(frame.attrs or {})
        originals = {card.get("id"): card for card in original.get("кадры", [])}
        pending = [card["id"] for card in original.get("кадры", [])
                   if card.get("активен") is not False]
        if not pending:
            continue
        _, compiled = compile_cards(
            project, frame, characters, locations, _METADATA_TEMPLATE, pending,
            metadata_only=True, allow_unready_location=True, allow_unproven_end=True,
        )
        # compile_cards already clones in production; the copy keeps mocked or
        # caller-supplied compilers from being mutated by chain metadata.
        compiled = copy.deepcopy(compiled)
        cards_for_chain: list[Mapping[str, Any]] = list(compiled)
        chain = build_scene_chain(cards_for_chain)
        for card in compiled:
            contract = card.get("image_prompt") or {}
            for phase in ("start", "end"):
                state = contract.get(phase)
                entry = chain.get((str(card.get("id") or ""), phase))
                if not isinstance(state, dict):
                    continue
                data = state.setdefault("shot_data", {})
                if not isinstance(data, dict):
                    continue
                if entry is not None and (entry.get("previous") or entry.get("start_fixed")):
                    data["reference_chain"] = entry
                else:
                    data.pop("reference_chain", None)
        previous_states: dict[tuple[str, str], Any] = {}
        for card in compiled:
            contract = card.get("image_prompt") or {}
            for phase in ("start", "end"):
                state = contract.get(phase)
                if isinstance(state, dict):
                    previous_states[(str(card.get("id") or ""), phase)] = state
        skipped_ids.extend(
            card["id"]
            for card in compiled
            if _accepted_unchanged(
                originals[card["id"]],
                card,
                node_key,
                characters=characters,
                props=props,
                previous_states=previous_states,
            )
        )
        compiled = [card for card in compiled if card["id"] not in skipped_ids]
        if not compiled:
            accept_frame_progress(frame, original)
            continue
        generated = []
        pending_shorten = []
        for card in compiled:
            value = assemble_card(
                card,
                originals[card["id"]],
                characters=characters,
                props=props,
                previous_states=previous_states,
                enforce_length=False,
            )
            contract = value["image_prompt"]
            for phase, field in (("start", "промт_картинки"), ("end", "промт_картинки_конец")):
                state = contract.get(phase)
                if state is None or len(value[field]) <= LIMIT:
                    continue
                # Only the body is rewritten; code-owned reference/background/
                # note/lock blocks stay exact and are appended by finish().
                body = prompt_body(value[field], state, value)
                if body is None:
                    raise ValueError(f"{value.get('id')} {phase}: code-owned prompt blocks missing")
                state["required_text"] = [line for line in body.splitlines() if line.strip()]
                pending_shorten.append((value, contract, phase, field, body, state))
            generated.append(value)
        if pending_shorten:
            from app.services.plan_cinema.prompt_shortening import shorten_prompt

            semaphore = asyncio.Semaphore(4)

            async def _shorten(item):
                value, contract, phase, field, body, state = item
                async with semaphore:
                    return item, await shorten_prompt(project, node_key, body, state, value, assembled=True)

            # Independent shots of one scene are shortened concurrently; model
            # accounting still happens per call, DB writes stay after all of them.
            for (value, contract, phase, field, _body, _state), (prompt, evidence) in [
                (item, result) for item, result in
                await asyncio.gather(*[_shorten(item) for item in pending_shorten])
            ]:
                state = contract[phase]
                state["prompt"] = value[field] = prompt
                if evidence is not None:
                    contract.setdefault("semantic_shortening", {})[phase] = evidence
                    contract["prompt_author"] = "code+semantic_rewrite"
        for value in generated:
            value["image_prompt"]["prompt_node"] = node_key
        prepared.append((frame, compiled, generated))
        await session.execute(select(Frame).where(Frame.id == frame.id).execution_options(populate_existing=True))
        current = frame.attrs or {}
        fresh_characters = await apply.load_characters(session, project)
        fresh_locations = await load_locations(session, project)
        scene_code = str(current.get("фон") or "").strip()
        default_location = None

        def location_for(present: dict[str, Any], code: str) -> dict[str, Any]:
            nonlocal default_location
            if code and code != scene_code:
                return location_reference(project, current, fresh_locations, present, allow_unready=True)
            if default_location is None:
                default_location = location_reference(project, current, fresh_locations, allow_unready=True)
            return default_location

        for card in compiled:
            present: dict[str, Any] = next(
                (row for row in current.get("кадры", []) if row.get("id") == card["id"]), {}
            )
            code = str(present.get("фон_код") or card.get("фон_код") or "").strip()
            card_location = location_for(present, code)
            if source_fingerprint(present, current, fresh_characters, card_location) != card["image_prompt"]["source_fingerprint"]:
                raise ValueError("Шоты или референсы изменились; запись отменена")
        by_id = {card["id"]: card for card in generated}
        merged = [by_id.get(card.get("id"), copy.deepcopy(card)) for card in current.get("кадры", [])]
        await apply.write_scene_attrs(session, project, str(frame.uuid), {"кадры": merged})
        if merged and merged[0].get("id") in by_id:
            frame.image_prompt = merged[0]["промт_картинки"]
        await session.commit()
        accept_frame_progress(frame, original)
    count = sum(len(generated) for _, _, generated in prepared)
    model_calls = sum(record.get("model_calls", 0) for _, _, generated in prepared for card in generated
                      for record in card["image_prompt"].get("semantic_shortening", {}).values())
    path = apply.save_artifact(project, node_key, "assembled-image-prompts-node.json", {
        "source_mode": "shots_direct_assembled_v1", "model_calls": model_calls, "skipped_shot_ids": skipped_ids,
        "shot_ids": [card["id"] for _, _, generated in prepared for card in generated],
    })
    return nodes.NodeResult(reply_text=f"Промты картинок: записано {count} шотов из готовых значений; вызовов модели {model_calls}", output_paths=[Path(path)])
