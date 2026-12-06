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
_MANIFEST_FIELDS = (*_LOCATION_FIELDS, "path", "manifest", "ready")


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
    allowed_aliases = {pattern for code in visible for pattern in aliases.get(code, {re.escape(code)})}
    absent = {pattern for code, patterns in aliases.items() if code not in visible for pattern in patterns if pattern not in allowed_aliases}
    if not absent:
        return raw.strip()
    human = r"(?<![\w])(?:" + "|".join(sorted(absent, key=len, reverse=True)) + r")(?![\w])"
    if not re.search(human, raw, re.IGNORECASE):
        return raw.strip()
    visible_codes = set(visible)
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


def _location(attrs: Mapping[str, Any], location: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    passport = old._mapping(attrs.get("паспорт_локации"), "паспорт_локации")
    old._text(passport.get("id"), "паспорт_локации.id")
    description = str(passport.get("description") or "")
    manifest = old._mapping(location, "location")
    for key in ("code", "location_id", "key", "sha256", "prompt", "instruction"):
        old._text(manifest.get(key), "location." + key)
    if manifest.get("ready") is not True:
        raise old.SourceError("location.ready: нужен проверенный полный референс")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", str(manifest["sha256"])):
        raise old.SourceError("location.sha256: нужен digest полного референса")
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


def _endpoint(shot: Mapping[str, Any], attrs: Mapping[str, Any], characters: Mapping[str, Any], camera: Mapping[str, Any], location: dict[str, Any], description: str, template: str, state: str, *, metadata_only: bool = False) -> dict[str, Any]:
    world = endpoint_shot(shot, attrs, state)
    appearance = old._appearance_map(world, characters)
    endpoint = camera[f"камера_{state}"]
    visible = old._visible(endpoint, characters, appearance)
    identities = [person["код"] for person in endpoint["видимые_персонажи"]]
    if len(identities) != len(set(identities)) or len(visible) != len({person["code"] for person in visible}):
        raise old.SourceError("Повтор персонажа или внешности в видимом составе")
    # World state is separate from optical/screen placement; no action prose leaks future phases.
    physical = world_text(world, identities)
    staging = str(world.get("кто_где") or "").strip()
    poses = str(world.get("позы") or "").strip()
    emotion = str(world.get("эмоции") or "").strip()
    task = str((shot.get("съемка") or {}).get("задача") or "").strip()
    visible_ids = set(identities) | {person["code"] for person in visible}
    staging = filter_human_absence(staging, characters, visible_ids)
    poses = filter_human_absence(poses, characters, visible_ids)
    emotion = filter_human_absence(emotion, characters, visible_ids)
    task = filter_human_absence(task, characters, visible_ids)
    task = re.sub(r"[,;]\s*не вводя\s+(?:тело|фигуру|персонажа|человека)\b[^.;]*", "", task, flags=re.IGNORECASE)
    endpoint = copy.deepcopy(endpoint)
    for field in ("положение", "высота", "крупность", "цель", "фокус"):
        endpoint[field] = filter_human_absence(str(endpoint[field]), characters, visible_ids)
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
            fields = world["пространство"]["state"][identity]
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
    context = "\n".join(details[:sum(bool(value) for value in (staging, poses, emotion))])
    physical = filter_human_absence("\n".join(details[sum(bool(value) for value in (staging, poses, emotion)):]), characters, visible_ids)
    drawing = "Персонажи в кадре: " + ", ".join(person["code"] for person in visible) + "." if visible else ""
    people = "; ".join(f"{p['code']}: экран {filter_human_absence(p['position'], characters, visible_ids)}; видно {filter_human_absence(p['visibility'], characters, visible_ids)}" for p in visible)
    exclusion = ""
    people = "\n".join(part for part in (context, drawing, people, physical) if part)
    angle = endpoint["ракурс"]
    camera_text = "КАМЕРА ШОТА:\n" + "\n".join([
        "Задача/субъект: " + task,
        "Точка: " + endpoint["положение"], "Высота: " + endpoint["высота"],
        "План: " + endpoint["крупность"], "Направление/видимое окружение: " + endpoint["цель"],
        "Фокус: " + endpoint["фокус"],
        *[f"Ракурс субъекта {key}: {angle[key]}" for key in ("горизонтальный", "вертикальный", "показ")],
    ])
    orientation = location_view_text(location, shot["съемка"][state], compact=True)
    geometry = ""
    refs = "Image 1 — полный референс локации целиком; камера и кадрирование из Шота."
    if orientation:
        refs += " " + orientation
    refs += " Внешность только по референсам: " + ", ".join(p["code"] for p in visible) + "." if visible else " Референсов персонажей нет."
    values = {
        "кадр_id": str(shot["id"]), "состояние": ("СТАРТ" if state == "начало" else "КОНЕЦ") + ": один неподвижный снимок; не объединять фазы/движение/монтаж.",
        "камера": camera_text, "цель": "Задача кадра: " + task + ". Направление и окружение: " + endpoint["цель"], "пространство": "",
        "персонажи": people, "фон": geometry, "референсы": refs,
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
                *[str(angle[key]) for key in ("горизонтальный", "вертикальный", "показ")],
                *additional,
                *[f"{person['code']}: экран {person['position']}; видно {person['visibility']}" for person in visible]]
    required = list(dict.fromkeys(old._substitute(value, appearance) for value in required if value))
    return {"prompt": prompt, "visible_characters": visible, "location": copy.deepcopy(location),
            "required_text": required,
            "shot_data": {"positive_frame_only": True, "кто_где": staging, "позы": poses, "эмоции": emotion, "задача": task,
                          "контекст_мира": old._substitute(context, appearance),
                          "исключения": old._substitute(exclusion, appearance),
                          "геометрия_локации": old._substitute(geometry, appearance),
                          "оптика_шота": old._substitute(camera_text, appearance),
                          "камера": copy.deepcopy(shot["съемка"][state]), "ориентация_локации": orientation}}


def build_card(shot: Mapping[str, Any], attrs: Mapping[str, Any], characters: Mapping[str, Any], location: Mapping[str, Any], template: str, *, metadata_only: bool = False) -> dict[str, Any]:
    """Clone a raw card; fail closed on missing sources, ambiguous END or oversized prompts."""
    card = copy.deepcopy(dict(shot))
    contract: dict[str, Any] = {"version": 2, "source_mode": SOURCE_MODE, "status": "blocked", "reasons": [],
        "source_fingerprint": source_fingerprint(shot, attrs, characters, location), "start": None, "end": None, "location": None}
    try:
        manifest, description = _location(attrs, location)
        plan = camera_plan_from_attrs(attrs, registry=list(characters.values()))
        camera = old._one_row(plan, old._text(shot.get("id"), "shot.id"), "съемка")
        if old._unsupported_layout(shot, camera):
            raise old.SourceError("Многопанельный шот не поддерживается")
        contract["start"] = _endpoint(shot, attrs, characters, camera, manifest, description, template, "начало", metadata_only=metadata_only)
        if (shot.get("съемка") or {}).get("точность") != "одна картинка":
            contract["end"] = _endpoint(shot, attrs, characters, camera, manifest, description, template, "конец", metadata_only=metadata_only)
        contract.update(status="ready", location=manifest)
    except (ValueError, TypeError, KeyError) as exc:
        contract.update(status="blocked", reasons=[str(exc)], start=None, end=None)
    card["image_prompt_v2"] = contract
    for key in ("промт_картинки", "промт_картинки_конец", "промт_старт", "промт_конец", "промт"):
        card[key] = ""
    card["панель_фона"] = 0
    if contract["status"] == "ready":
        card["промт_картинки"] = contract["start"]["prompt"]
        if contract["end"] is not None:
            card["промт_картинки_конец"] = contract["end"]["prompt"]
    return card
