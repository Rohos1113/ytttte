"""Pure still compiler from current Shots and a whole-location reference (no BG plan)."""
from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from typing import Any

from app.services.plan_cinema import image_prompts_v2 as old
from app.services.plan_cinema.location_prompt_view import location_view_text
from app.services.plan_cinema.shot_camera import camera_plan_from_attrs
from app.services.plan_cinema.shot_endpoint_state import endpoint_shot, world_text

SOURCE_MODE = "shots_direct_v1"
LOCATION_GEOMETRY_RULE = "Не менять материалы/цвета, мебель, число/места предметов, стены/двери. Два вида одной комнаты; не зеркалить/перестраивать."
_LOCATION_FIELDS = ("code", "id", "location_id", "key", "sha256", "prompt", "layout", "instruction", "view_orientations")
_MANIFEST_FIELDS = (*_LOCATION_FIELDS, "path", "manifest", "ready", "passport_only", "description", "name")


def filter_human_absence(raw: str, characters: Mapping[str, Any], visible: set[str]) -> str:
    """Render visible people only; object/cardinal clauses remain independently intact."""
    if not raw:
        return ""
    records = re.split(r"\n\s*\n|(?<=[.!?;])\s+(?=[^.!?;\n]{0,70}\(?c\d+\)?)", raw)
    kept_records = []
    for record in records:
        header = re.split(r"[—:]|\.(?:\s|$)", record, maxsplit=1)[0]
        owner_codes = old._CODE.findall(header)
        if owner_codes and owner_codes[0] not in visible:
            continue
        kept_records.append(record)
    raw = "\n\n".join(kept_records)
    visible_codes = {code for code in visible if code}
    aliases: dict[str, set[str]] = {}
    roles = {"мать": r"мат(?:ь|ери|ерью)", "отец": r"от(?:ец|ца|цу|цом|це)", "сын": r"сын(?:а|у|ом|е)?"}
    for code, person in characters.items():
        name = str((person or {}).get("имя") or (person or {}).get("name") or "")
        words = re.findall(r"[А-Яа-яЁёA-Za-z]+", name)
        patterns = {re.escape(code)}
        if words:
            first = words[0].casefold()
            if first in roles:
                patterns.add(roles[first])
            elif len(first) > 2:
                patterns.add(re.escape(words[0]) + r"[а-яё]*")
        aliases[code] = patterns
    allowed_aliases = {pattern for code in visible_codes for pattern in aliases.get(code, {re.escape(code)})}
    absent = {pattern for code, patterns in aliases.items() if code not in visible for pattern in patterns if pattern not in allowed_aliases}
    if not absent:
        return raw.strip()
    human = r"(?<![\w])(?:" + "|".join(sorted(absent, key=len, reverse=True)) + r")(?![\w])"
    if not re.search(human, raw, re.IGNORECASE):
        return raw.strip()
    result = []
    for sentence in re.split(r"(?<=[.!?])\s+|[;\n]+", raw):
        kept = []
        for clause in re.split(r",\s*(?!\d)", sentence):
            if not re.search(human, clause, re.IGNORECASE):
                kept.append(clause)
                continue
            codes = set(old._CODE.findall(clause))
            object_join = re.search(human + r"(?:\s*\(?c\d+\)?)?\s+и\s+", clause, re.IGNORECASE)
            if object_join:
                clause = clause[:object_join.start()] + clause[object_join.end():]
            elif codes & visible_codes or any(re.search(r"(?<!\w)(?:" + pattern + r")(?!\w)", clause, re.IGNORECASE) for pattern in allowed_aliases):
                clause = re.sub(r"\b(?:на|к|с|за|перед|от|рядом с)\s+" + human, "", clause, flags=re.IGNORECASE)
                clause = re.sub(human, "", clause, flags=re.IGNORECASE)
            else:
                continue
            clause = re.sub(r"\(\s*\)", "", clause)
            clause = re.sub(r"\s{2,}", " ", clause).strip(" ,;—-")
            if clause:
                kept.append(clause)
        if kept:
            result.append(", ".join(kept).strip())
    return "; ".join(result).strip()


def _context_only_people(text: str, characters: Mapping[str, Any], visible: set[str]) -> bool:
    """Classify composite prose; never edit or infer its physical meaning."""
    if re.search(r"других (?:людей|персонажей)|без (?:людей|посетительницы|фигуры)|отсутстви[ея]|вне кадра|вне изображения", text, re.IGNORECASE):
        return True
    for code, person in characters.items():
        if code in visible:
            continue
        name = str((person or {}).get("имя") or "")
        aliases = [code, *[word for word in re.findall(r"[А-Яа-яЁё]+", name) if word[:1].isupper() and len(word) > 3]]
        if any(re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text, re.IGNORECASE) for alias in aliases):
            return True
    return False


_ANGLE_KEYS = ("горизонтальный", "вертикальный", "показ")
_END_ONLY_EFFECT = re.compile(
    r"(?:при\s+подъ[её]м|при\s+поднятии|при\s+движении|при\s+входе|при\s+повороте|"
    r"возника(?:ет|ют)|возник(?:ает|ла|ло)?\b|вспых\w*|появля\w*|"
    r"входит\s+в\s+кадр|к\s+концу|в\s+конце|после\s+подъ[её]ма|начинает\s+поднима)",
    re.IGNORECASE,
)


def _angle_values(angle: Any) -> list[str]:
    if isinstance(angle, Mapping):
        return [str(angle[key]) for key in _ANGLE_KEYS if angle.get(key)]
    text = str(angle or "").strip()
    return [text] if text else []


def _angle_lines(angle: Any) -> list[str]:
    if isinstance(angle, Mapping):
        return [f"Ракурс субъекта {key}: {angle[key]}" for key in _ANGLE_KEYS if angle.get(key)]
    text = str(angle or "").strip()
    return [f"Ракурс: {text}"] if text else []


def _item_names(attrs: Mapping[str, Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    if not isinstance(attrs, Mapping):
        return names
    for key, raw in attrs.items():
        if not isinstance(key, str) or not any(token in key.casefold() for token in ("предмет", "item")):
            continue
        if isinstance(raw, Mapping):
            rows: list[Any] = list(raw.items())
        elif isinstance(raw, list):
            rows = raw
        else:
            continue
        for row in rows:
            if isinstance(row, Mapping):
                code = row.get("код") or row.get("code") or row.get("id")
                name = row.get("название") or row.get("имя") or row.get("name") or row.get("title")
                if code and name:
                    names.setdefault(str(code), str(name))
            elif isinstance(row, tuple) and len(row) == 2 and isinstance(row[0], str) and isinstance(row[1], str):
                names.setdefault(row[0], row[1])
    return names


def _appearance_map(world: Mapping[str, Any], characters: Mapping[str, Any]) -> dict[str, str]:
    """Use a registry variant code when present; new shots may keep prose here."""
    state = (world.get("пространство") or {}).get("state") or {}
    mapping: dict[str, str] = {}
    if not isinstance(state, Mapping):
        return mapping
    for identity, fields in state.items():
        if not isinstance(fields, Mapping) or str(identity) not in characters:
            continue
        appearance = fields.get("appearance")
        mapping[str(identity)] = appearance if isinstance(appearance, str) and appearance in characters else str(identity)
    return mapping


def _appearance_notes(world: Mapping[str, Any], identities: list[str], characters: Mapping[str, Any],
                      visible_ids: set[str]) -> list[str]:
    state = (world.get("пространство") or {}).get("state") or {}
    notes: list[str] = []
    if not isinstance(state, Mapping):
        return notes
    for identity in identities:
        fields = state.get(identity)
        if not isinstance(fields, Mapping):
            continue
        appearance = fields.get("appearance")
        if isinstance(appearance, str) and appearance.strip() and appearance not in characters:
            note = filter_human_absence(f"{identity} — {appearance.strip()}", characters, visible_ids)
            if note:
                notes.append(note)
    return notes


def _effect_rows(shot: Mapping[str, Any]) -> list[str]:
    raw = shot.get("эффекты")
    if not isinstance(raw, list):
        return []
    rows = []
    for row in raw:
        if isinstance(row, Mapping):
            kind = str(row.get("тип") or row.get("type") or "").strip()
            what = str(row.get("что") or row.get("what") or "").strip()
            where = str(row.get("где") or row.get("where") or "").strip()
            text = what
            if kind:
                text = f"{kind} — {what}" if what else kind
            if where:
                text = f"{text}; {where}" if text else where
        else:
            text = str(row or "").strip()
        if text:
            rows.append(text)
    return rows


def _effect_lines(shot: Mapping[str, Any], state: str, *, pair: bool,
                  characters: Mapping[str, Any], visible_ids: set[str]) -> list[str]:
    """Keep visible shot effects; for a pair, moment-only effects belong to END."""
    lines = []
    for text in _effect_rows(shot):
        if pair and state == "начало" and _END_ONLY_EFFECT.search(text.casefold()):
            continue
        text = filter_human_absence(text, characters, visible_ids)
        if text:
            lines.append("- " + text)
    return lines


def _raw_shot(shot: Mapping[str, Any]) -> Any:
    return old._clean({key: value for key, value in shot.items() if key not in {"фон", "фон_код", "постановка_фонов", "постановка_камеры"}})


def source_fingerprint(shot: Mapping[str, Any], attrs: Mapping[str, Any], characters: Mapping[str, Any], location: Mapping[str, Any]) -> str:
    return old._digest({
        "prompt_policy": "positive-visible-frame-no-location-prose-v8",
        "source_mode": SOURCE_MODE, "shot": _raw_shot(shot), "shots": [_raw_shot(row) for row in attrs.get("кадры", []) if isinstance(row, Mapping)],
        "initial": old._clean(attrs.get("начальное_состояние")),
        "terminal": old._clean(attrs.get("конечное_состояние")), "passport": old._clean(attrs.get("паспорт_локации")),
        "characters": old._registry_sources(characters, {})["characters"],
        "location": {key: old._clean(location.get(key)) for key in _LOCATION_FIELDS},
    })


def _location(attrs: Mapping[str, Any], location: Mapping[str, Any], *, require_ready: bool = True) -> tuple[dict[str, Any], str]:
    passport = old._mapping(attrs.get("паспорт_локации"), "паспорт_локации")
    old._text(passport.get("id"), "паспорт_локации.id")
    description = str(passport.get("description") or "")
    manifest = old._mapping(location, "location")
    ready = manifest.get("ready") is True
    if require_ready or ready:
        for key in ("code", "location_id", "key", "sha256", "prompt", "instruction"):
            old._text(manifest.get(key), "location." + key)
        if not ready:
            raise old.SourceError("location.ready: нужен проверенный полный референс")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", str(manifest["sha256"])):
            raise old.SourceError("location.sha256: нужен digest полного референса")
        if manifest["location_id"] != passport["id"]:
            raise old.SourceError("location.location_id не совпадает с паспортом")
    else:
        # Текстовому промту достаточно паспорта локации. Готовый рендер
        # подключается на этапе генерации картинки, а не блокирует промт.
        old._text(manifest.get("code"), "location.code")
        old._text(manifest.get("location_id"), "location.location_id")
        if manifest["location_id"] != passport["id"]:
            raise old.SourceError("location.location_id не совпадает с паспортом")
    return copy.deepcopy({key: manifest[key] for key in _MANIFEST_FIELDS if key in manifest}), description


def _render_metadata(template: str, values: Mapping[str, str]) -> str:
    if not isinstance(template, str) or not template.strip():
        raise old.SourceError("отсутствует текст шаблона")
    found = set(old._TOKEN.findall(template))
    if found != old.PLACEHOLDERS:
        raise old.SourceError(f"шаблон: неверные переменные (пропущены {sorted(old.PLACEHOLDERS - found)}, неизвестны {sorted(found - old.PLACEHOLDERS)})")
    return old._TOKEN.sub(lambda match: values[match.group(1)], template).strip()


def _endpoint(shot: Mapping[str, Any], attrs: Mapping[str, Any], characters: Mapping[str, Any], camera: Mapping[str, Any], location: dict[str, Any], description: str, template: str, state: str, *, metadata_only: bool = False, allow_unproven_end: bool = False) -> dict[str, Any]:
    world = endpoint_shot(shot, attrs, state, allow_unproven_end=allow_unproven_end)
    appearance = _appearance_map(world, characters)
    endpoint = camera[f"камера_{state}"]
    # Модель иногда дублирует того же видимого человека в списке (например,
    # второй записью «тот же видимый человек / не применяется»). Один код —
    # один видимый человек: оставляем первую реальную запись, иначе «Промты»
    # падают на «повторе персонажа или внешности».
    people: list[dict[str, Any]] = []
    seen_people: set[str] = set()
    for person in endpoint["видимые_персонажи"]:
        code = str(person.get("код") or "").strip()
        if not code or code in seen_people:
            continue
        seen_people.add(code)
        people.append({**person, "код": code})
    # Named groups/extras carry screen descriptions but have no portrait ref.
    visible = [
        {"code": appearance.get(person["код"], person["код"]),
         "position": person["положение"], "visibility": person["видимость"]}
        for person in people if person["код"] in characters
    ]
    identities = [person["код"] for person in people]
    if len(identities) != len(set(identities)) or len(visible) != len({person["code"] for person in visible}):
        raise old.SourceError("Повтор персонажа или внешности в видимом составе")
    # World state is separate from optical/screen placement; no action prose leaks future phases.
    physical = world_text(world, identities)
    staging = str(world.get("кто_где") or "").strip()
    poses = str(world.get("позы") or "").strip()
    emotion = str(world.get("эмоции") or "").strip()
    task = str((shot.get("съемка") or {}).get("задача") or "").strip()
    visible_ids = set(identities) | {person["code"] for person in visible}
    appearance_lines = [old._substitute(note, appearance) for note in _appearance_notes(world, identities, characters, visible_ids)]
    staging = filter_human_absence(staging, characters, visible_ids)
    poses = filter_human_absence(poses, characters, visible_ids)
    emotion = filter_human_absence(emotion, characters, visible_ids)
    task = filter_human_absence(task, characters, visible_ids)
    task = re.sub(r"[,;]\s*не вводя\s+(?:тело|фигуру|персонажа|человека)\b[^.;]*", "", task, flags=re.IGNORECASE)
    filming = shot.get("съемка") or {}
    pair = filming.get("точность") != "одна картинка"
    action = ""
    if not pair:
        # Shot action is the authoritative technical text; off-frame names in it
        # are direction context ("к Лоргару"), not an instruction to draw them.
        action = str(shot.get("действие") or "").strip()
        if set(re.findall(r"\bc\d{2,}\b", action)) - visible_ids:
            action = filter_human_absence(action, characters, visible_ids)
    action_line = "Действие: " + action if action else ""
    item_codes = {str(code) for code in (shot.get("предметы") or []) if isinstance(code, str)}
    item_names = _item_names(attrs)
    raw_item_names = attrs.get("предметы") if isinstance(attrs, Mapping) else None
    if isinstance(raw_item_names, list) and len(raw_item_names) == len(item_codes):
        for code, name in zip((str(code) for code in shot.get("предметы") or []), raw_item_names, strict=False):
            if isinstance(name, str) and name.strip():
                item_names.setdefault(code, name.strip())
    objects = [person for person in people
               if person["код"] not in characters
               and (person["код"] in item_codes or re.fullmatch(r"p\d+", person["код"]))]
    object_codes = {person["код"] for person in objects}
    object_lines = []
    for person in objects:
        name = item_names.get(person["код"], person["код"])
        label = f"{person['код']} {name}" if name != person["код"] else person["код"]
        line = filter_human_absence(f"{label} — экран {person['положение']}; видно {person['видимость']}", characters, visible_ids)
        if line:
            object_lines.append(line)
    effects_lines = _effect_lines(shot, state, pair=pair, characters=characters, visible_ids=visible_ids)
    action = old._substitute(action, appearance) if action else action
    action_line = "Действие: " + action if action else ""
    effects_lines = [old._substitute(line, appearance) for line in effects_lines]
    object_lines = [old._substitute(line, appearance) for line in object_lines]
    endpoint = copy.deepcopy(endpoint)
    for field in ("положение", "высота", "крупность", "цель", "фокус"):
        endpoint[field] = filter_human_absence(str(endpoint[field]), characters, visible_ids)
    camera_for_prompt = copy.deepcopy(shot["съемка"][state])
    for target, field in (("точка", "положение"), ("высота", "высота"), ("план", "крупность"),
                          ("направление", "цель"), ("фокус", "фокус"), ("ракурс", "ракурс")):
        camera_for_prompt[target] = copy.deepcopy(endpoint[field])
    for person in visible:
        person["position"] = filter_human_absence(person["position"], characters, visible_ids)
        person["visibility"] = filter_human_absence(person["visibility"], characters, visible_ids)
    details = []
    additional = []
    if staging:
        details.append("Места: " + staging)
    if poses:
        details.append("Позы: " + poses)
    if emotion:
        details.append("Эмоции: " + emotion)
    # Keep structured physical facts not already included verbatim in the full
    # source prose; never replace a detailed address with a short zone label.
    if not staging or not poses:
        details.append("Физическое состояние: " + physical)
        additional.append(physical)
    else:
        missing = []
        for identity in identities:
            fields = world["пространство"]["state"].get(identity, {})
            chunks = re.split(r"\n\s*\n", staging + "\n\n" + poses)
            prose = " ".join(chunk for chunk in chunks if set(old._CODE.findall(chunk)) == {identity}).casefold()
            facts = [f"{name}: {fields[name]}" for name in ("zone", "pose", "facing")
                     if fields.get(name) and str(fields[name]).casefold() not in prose]
            if "holding" in fields:
                holding = ", ".join(fields["holding"]) or "ничего"
                if fields["holding"] or not any(term in prose for term in ("ничего не держит", "руки свободны", "держит: ничего")):
                    facts.append("держит: " + holding)
            if facts:
                missing.append(identity + " — " + "; ".join(facts))
        if missing:
            details.append("Дополнительные физические факты: " + ". ".join(missing))
            additional.extend(missing)
    additional = [filter_human_absence(value, characters, visible_ids) for value in additional]
    physical = filter_human_absence(physical, characters, visible_ids)
    extras = [person for person in people if person["код"] not in characters and person["код"] not in object_codes]
    extra_text = "; ".join(f"{person['код']}: экран {person['положение']}; видно {person['видимость']}" for person in extras)
    if extra_text:
        staging = "\n".join(part for part in (staging, "Массовка: " + extra_text) if part)
    context = "\n".join(details[:sum(bool(value) for value in (staging, poses, emotion))])
    physical = filter_human_absence("\n".join(details[sum(bool(value) for value in (staging, poses, emotion)):]), characters, visible_ids)
    drawing = "Персонажи в кадре: " + ", ".join(person["code"] for person in visible) + "." if visible else ""
    people_text = "; ".join(f"{p['code']}: экран {filter_human_absence(p['position'], characters, visible_ids)}; видно {filter_human_absence(p['visibility'], characters, visible_ids)}" for p in visible)
    exclusion = ""
    people_block = "\n".join(part for part in (context, drawing, people_text, physical) if part)
    angle = endpoint["ракурс"]
    camera_text = "КАМЕРА ШОТА:\n" + "\n".join([
        "Задача/субъект: " + task,
        "Точка: " + endpoint["положение"], "Высота: " + endpoint["высота"],
        "План: " + endpoint["крупность"], "Направление/видимое окружение: " + endpoint["цель"],
        "Фокус: " + endpoint["фокус"],
        *_angle_lines(angle),
    ])
    orientation = filter_human_absence(
        location_view_text(location, shot["съемка"][state], compact=True), characters, visible_ids,
    )
    geometry = ""
    refs = "Image 1 — полный референс локации целиком; камера и кадрирование из Шота."
    if orientation:
        refs += " " + orientation
    refs += " Внешность только по референсам: " + ", ".join(p["code"] for p in visible) + "." if visible else " Референсов персонажей нет."
    values = {
        "кадр_id": str(shot["id"]), "состояние": ("СТАРТ" if state == "начало" else "КОНЕЦ") + ": один неподвижный снимок; не объединять фазы/движение/монтаж.",
        "камера": camera_text, "цель": "Задача кадра: " + task + ". Направление и окружение: " + endpoint["цель"], "пространство": "",
        "персонажи": people_block, "фон": geometry, "референсы": refs,
    }
    values = {key: old._substitute(value, appearance) for key, value in values.items()}
    allowed = {p["code"] for p in visible}
    mentioned = set(old._CODE.findall("\n".join(values.values())))
    if mentioned - set(characters):
        raise old.SourceError("Текст источников содержит неизвестный код персонажа")
    contextual = mentioned - allowed
    direct_template = template.replace(
        "Используй один выбранный вид фона как одно целое изображение; не воспроизводи лист референса, сетку или другие панели.",
        "Полный референс — геометрия декорации; выбери камеру только из съемки шота, не воспроизводи панели/сетку.",
    )
    render = _render_metadata if metadata_only else old._render
    prompt = render(old._substitute(direct_template, appearance), values)
    if set(old._CODE.findall(prompt)) - allowed - contextual:
        raise old.SourceError("Шаблон добавляет персонажей вне текущей съемки")
    required = [camera_text, context, drawing, exclusion, geometry, task, orientation, endpoint["положение"], endpoint["высота"],
                endpoint["крупность"], endpoint["цель"], endpoint["фокус"],
                *_angle_values(angle), action_line, *appearance_lines, *object_lines, *effects_lines,
                *additional,
                *[f"{person['code']}: экран {person['position']}; видно {person['visibility']}" for person in visible]]
    original_context = {"задача": str((shot.get("съемка") or {}).get("задача") or ""),
                        "кто_где": str(world.get("кто_где") or ""), "позы": str(world.get("позы") or ""),
                        "эмоции": str(world.get("эмоции") or ""), "камера": copy.deepcopy(camera_for_prompt)}
    if any(_context_only_people(str(value), characters, visible_ids)
           for value in (task, staging, poses, emotion, *[str(endpoint[field]) for field in ("положение", "высота", "цель", "фокус")])):
        # Full-scene tasks and mixed-person prose remain available to the model as
        # context. Exact required facts come from the verified selected world state
        # and independently attributed camera fields, never from text rewriting.
        attributed = [paragraph for text in (staging, poses, emotion)
                      for paragraph in re.split(r"\n\s*\n", text)
                      if set(old._CODE.findall(paragraph)) and set(old._CODE.findall(paragraph)) <= visible_ids
                      and not _context_only_people(paragraph, characters, visible_ids)]
        missing_physical = []
        for identity in identities:
            fields = world["пространство"]["state"].get(identity, {})
            evidence = "\n".join(paragraph for paragraph in attributed if set(old._CODE.findall(paragraph)) == {identity}).casefold()
            facts = [f"{label}: {fields[field]}" for field, label in (("zone", "место"), ("facing", "корпус/взгляд"), ("pose", "поза"))
                     if fields.get(field) and str(fields[field]).casefold() not in evidence]
            if "holding" in fields and fields["holding"] and any(str(item).casefold() not in evidence for item in fields["holding"]):
                facts.append("держит: " + ", ".join(fields["holding"]))
            if facts:
                line = filter_human_absence(identity + " — " + "; ".join(facts), characters, visible_ids)
                if line:
                    missing_physical.append(line)
        required = [*attributed, *missing_physical, drawing, orientation,
                    *[str(endpoint[field]) for field in ("положение", "высота", "крупность", "цель", "фокус")
                      if not _context_only_people(str(endpoint[field]), characters, visible_ids)],
                    *_angle_values(angle), action_line, *appearance_lines, *object_lines, *effects_lines,
                    *[f"{person['code']}: экран {person['position']}; видно {person['visibility']}" for person in visible]]
    required = list(dict.fromkeys(old._substitute(value, appearance) for value in required if value))
    return {"prompt": prompt, "visible_characters": visible, "location": copy.deepcopy(location),
            "required_text": required,
            "shot_data": {"source_context": original_context, "positive_frame_only": True, "кто_где": staging, "позы": poses, "эмоции": emotion, "задача": task,
                          "контекст_мира": old._substitute(context, appearance),
                          "исключения": old._substitute(exclusion, appearance),
                          "геометрия_локации": old._substitute(geometry, appearance),
                          "оптика_шота": old._substitute(camera_text, appearance),
                          "действие": action, "эффекты": effects_lines, "предметы_в_кадре": object_lines,
                          "внешность_в_кадре": appearance_lines,
                          "предметы_имена": {code: item_names.get(code, code) for code in sorted(object_codes)},
                          "камера": copy.deepcopy(camera_for_prompt), "ориентация_локации": orientation}}


def build_card(shot: Mapping[str, Any], attrs: Mapping[str, Any], characters: Mapping[str, Any], location: Mapping[str, Any], template: str, *, metadata_only: bool = False, allow_unready_location: bool = False, allow_unproven_end: bool = False) -> dict[str, Any]:
    """Clone a raw card; fail closed on missing sources, ambiguous END or oversized prompts."""
    card = copy.deepcopy(dict(shot))
    contract: dict[str, Any] = {"version": 2, "source_mode": SOURCE_MODE, "status": "blocked", "reasons": [],
        "source_fingerprint": source_fingerprint(shot, attrs, characters, location), "start": None, "end": None, "location": None}
    try:
        manifest, description = _location(attrs, location, require_ready=not allow_unready_location)
        plan = camera_plan_from_attrs(attrs, registry=list(characters.values()))
        camera = old._one_row(plan, old._text(shot.get("id"), "shot.id"), "съемка")
        if old._unsupported_layout(shot, camera):
            raise old.SourceError("Многопанельный шот не поддерживается")
        contract["start"] = _endpoint(shot, attrs, characters, camera, manifest, description, template, "начало", metadata_only=metadata_only, allow_unproven_end=allow_unproven_end)
        if (shot.get("съемка") or {}).get("точность") != "одна картинка":
            contract["end"] = _endpoint(shot, attrs, characters, camera, manifest, description, template, "конец", metadata_only=metadata_only, allow_unproven_end=allow_unproven_end)
        contract.update(status="ready", location=manifest)
    except (ValueError, TypeError, KeyError) as exc:
        contract.update(status="blocked", reasons=[str(exc)], start=None, end=None)
    card["image_prompt"] = contract
    for key in ("промт_картинки", "промт_картинки_конец", "промт_старт", "промт_конец", "промт"):
        card[key] = ""
    card["панель_фона"] = 0
    if contract["status"] == "ready":
        card["промт_картинки"] = contract["start"]["prompt"]
        if contract["end"] is not None:
            card["промт_картинки_конец"] = contract["end"]["prompt"]
    return card
