"""Pure, fail-closed still-prompt compilation from accepted camera/background v2.

No database, filesystem, settings, style resolution or model calls belong here.
Source fingerprints deliberately exclude generated prompt fields and styles so a
published card can be checked again against the same immutable source inputs.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

VERSION = 2
MAX_PROMPT_CHARS = 4877
POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")
PLACEHOLDERS = frozenset(
    {"кадр_id", "состояние", "камера", "цель", "пространство", "персонажи", "фон", "референсы"}
)
_GENERATED = frozenset(
    {
        "image_prompt_v2",
        "промт_картинки",
        "промт_картинки_конец",
        "панель_фона",
        "промт_без_стиля",
        "промт",
        "промт_старт",
        "промт_конец",
        "промт_старт_без_стиля",
        "промт_конец_без_стиля",
        "image_prompt",
    }
)
_CODE = re.compile(r"\bc\d{2,}\b", re.I)
_TOKEN = re.compile(r"{{\s*([^{}]+?)\s*}}")
_SPLIT = re.compile(
    r"split[ _-]?screen|сплит[ -]?скрин|двухпанельн|многопанельн|"
    r"раздел[её]нн\w*\s+экран|экран\s+раздел[её]н|двойной\s+экран|"
    r"(?:две|2)\s+панели\s+(?:в\s+одном\s+кадре|одновременно)|"
    r"(?:два|2)\s+плана\s+одновременно\s+в\s+одном\s+кадре",
    re.I,
)


class SourceError(ValueError):
    """An explicit missing/invalid source, never a reason to invent facts."""


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SourceError(f"{label}: нужна непустая строка")
    return value.strip()


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SourceError(f"{label}: нужен объект")
    return value


def _clean(value: Any) -> Any:
    """Remove outputs/style only; retain all raw shot/camera/spatial facts."""
    if isinstance(value, Mapping):
        return {
            str(k): _clean(v)
            for k, v in value.items()
            if str(k) not in _GENERATED and "style" not in str(k).lower() and "стиль" not in str(k).lower()
        }
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _registry_sources(characters: Mapping[str, Any], backgrounds: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "characters": {
            str(code): {
                key: _clean(row.get(key)) for key in ("id", "code", "имя", "внешность", "одежда", "правила")
            }
            for code, row in characters.items()
            if isinstance(row, Mapping)
        },
        "backgrounds": {
            str(code): {
                key: _clean(row.get(key))
                for key in ("id", "background_plan_version", "location_id", "source_key", "camera_source_keys", "виды", "покрытие")
            }
            for code, row in backgrounds.items()
            if isinstance(row, Mapping)
        },
    }


def source_fingerprint(
    shot: Mapping[str, Any],
    attrs: Mapping[str, Any],
    characters: Mapping[str, Any],
    backgrounds: Mapping[str, Any],
) -> str:
    """Renderer-verifiable per-card source hash; template and outputs are excluded."""
    sid = shot.get("id")
    plans = {}
    for key in ("постановка_фонов",):
        plan = attrs.get(key)
        if isinstance(plan, Mapping):
            plans[key] = {k: _clean(v) for k, v in plan.items() if k != "шоты"}
            plans[key]["шоты"] = [
                _clean(row)
                for row in plan.get("шоты", [])
                if isinstance(row, Mapping) and row.get("shot_id") == sid
            ]
        else:
            plans[key] = _clean(plan)
    return _digest(
        {
            "version": VERSION,
            "camera_contract": "shots.съемка-endpoint-world-v2",
            "scene_shots": _clean(attrs.get("кадры")),
            "terminal_state": _clean(attrs.get("конечное_состояние")),
            "shot": _clean(shot),
            "plans": plans,
            "passport": _clean(attrs.get("паспорт_локации")),
            "registries": _registry_sources(characters, backgrounds),
        }
    )


def _scene_parts(scene: Any) -> tuple[str, int, Mapping[str, Any]]:
    if isinstance(scene, Mapping):
        return str(scene.get("uuid") or ""), int(scene.get("number") or 0), scene.get("attrs") or {}
    return (
        str(getattr(scene, "uuid", "") or ""),
        int(getattr(scene, "number", 0) or 0),
        getattr(scene, "attrs", None) or {},
    )


def fingerprint_sources(
    scenes: Sequence[Any],
    characters: Mapping[str, Any],
    backgrounds: Mapping[str, Any],
    template: str,
) -> str:
    """Full pre-publication hash: raw ordered sources plus actual text template."""
    sources = []
    for scene in scenes:
        uuid, number, attrs = _scene_parts(scene)
        sources.append(
            {
                "uuid": uuid,
                "number": number,
                "attrs": {
                    key: _clean(attrs.get(key))
                    for key in ("кадры", "паспорт_локации", "постановка_фонов", "конечное_состояние")
                },
            }
        )
    return _digest(
        {
            "version": VERSION,
            "camera_contract": "shots.съемка-endpoint-world-v2",
            "scenes": sources,
            "template": template,
            "registries": _registry_sources(characters, backgrounds),
        }
    )


def _one_row(plan: Mapping[str, Any], sid: str, label: str) -> Mapping[str, Any]:
    rows = plan.get("шоты")
    if not isinstance(rows, list):
        raise SourceError(f"{label}: отсутствует список шоты")
    matches = [row for row in rows if isinstance(row, Mapping) and row.get("shot_id") == sid]
    if len(matches) != 1:
        raise SourceError(f"{label}: нужен ровно один shot_id {sid}")
    return matches[0]


def _unsupported_layout(shot: Mapping[str, Any], camera: Mapping[str, Any]) -> bool:
    # Depth planes, successive shots and independent start/end are not panels.
    explicit = ("layout", "формат", "композиция", "ракурс", "план", "тип_кадра", "описание_композиции")
    for source in (shot, camera):
        for key in explicit:
            value = source.get(key)
            text = (
                json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value or "")
            )
            if _SPLIT.search(text):
                return True
            if key in {"layout", "формат", "композиция"} and re.search(
                r"(?:две|2)\s+панели|multi[ _-]?panel", text, re.I
            ):
                return True
    return bool(_SPLIT.search(str(shot.get("действие") or "")))


def _appearance_map(shot: Mapping[str, Any], characters: Mapping[str, Any]) -> dict[str, str]:
    space = shot.get("пространство")
    state = space.get("state", {}) if isinstance(space, Mapping) else {}
    if not isinstance(state, Mapping):
        raise SourceError("пространство.state: нужен объект")
    result = {}
    for identity, value in state.items():
        if not _CODE.fullmatch(str(identity)) or not isinstance(value, Mapping) or "appearance" not in value:
            continue
        appearance = value["appearance"]
        if not isinstance(appearance, str) or not _CODE.fullmatch(appearance):
            raise SourceError(f"{identity}: appearance должен быть кодом реестра")
        if identity not in characters or appearance not in characters:
            raise SourceError(f"{identity}: неизвестный код identity/appearance {appearance}")
        result[str(identity)] = appearance
    return result


def _substitute(text: str, appearance: Mapping[str, str]) -> str:
    return _CODE.sub(lambda m: appearance.get(m.group(), m.group()), text)


def _visible(
    endpoint: Mapping[str, Any],
    characters: Mapping[str, Any],
    appearance: Mapping[str, str],
) -> list[dict[str, str]]:
    if "видимые_персонажи" not in endpoint:
        raise SourceError("камера: отсутствует видимые_персонажи (это не пустой состав)")
    rows = endpoint["видимые_персонажи"]
    if not isinstance(rows, list):
        raise SourceError("камера: видимые_персонажи должен быть списком")
    result = []
    for row in rows:
        person = _mapping(row, "видимый персонаж")
        identity = _text(person.get("код"), "персонаж.код")
        if identity not in characters or not _CODE.fullmatch(identity):
            raise SourceError(f"неизвестный код персонажа {identity}")
        code = appearance.get(identity, identity)
        if code not in characters:
            raise SourceError(f"неизвестный код внешности {code}")
        result.append(
            {
                "code": code,
                "position": _substitute(_text(person.get("положение"), "персонаж.положение"), appearance),
                "visibility": _substitute(_text(person.get("видимость"), "персонаж.видимость"), appearance),
            }
        )
    codes = [row["code"] for row in result]
    if len(codes) != len(set(codes)):
        raise SourceError("повтор видимой внешности: неоднозначная идентичность референса")
    return result


def _world_places(shot: Mapping[str, Any], codes: Sequence[str]) -> str:
    """«Кто где» по декорации — из карточки шота, а не из экранных сторон.

    В карточке кадра место записано словами сцены («у восточного края стола»,
    «в свободном проходе к востоку от стола»). Модель иначе расставляет людей
    по своему усмотрению: экранное положение без места в комнате ей ничего не
    говорит о мебели и проходах.
    """
    text = _text(shot.get("кто_где"), "")
    if not text:
        return ""
    # Место берём только из фразы, где «(cNN)» — подлежащее («… (c01) стоит у …»).
    # Упоминание в чужой фразе («рядом с отцом (c01)») или придаточное
    # («перед Аделфусом (c03), находящимся…») не должно давать чужое место.
    verbs = re.compile(
        r"(?:находящ\w*|находится|стоит|стоят|остановился|остановилась|остаётся|"
        r"сидит|лежит|расположен|прислонился|прислонилась|опирается|держит)"
    )
    places: dict[str, str] = {}
    for marker in re.finditer(r"\(\s*(c\d{2,})\s*\)", text, re.I):
        raw = text[marker.end():]
        has_dash = raw.lstrip().startswith("—")
        tail = raw.lstrip(" .;,—-")
        if not has_dash and not verbs.match(tail):
            continue
        place = re.split(r"\.\s", tail)[0].strip(" .;,—-")
        place = re.sub(r"\([^()]*\)", " ", place)
        place = re.sub(r"\s+", " ", place).strip(" .,;—")
        if place:
            places.setdefault(marker.group(1).lower(), place)
    parts = [f"{code} — {places[code.lower()]}" for code in codes if code.lower() in places]
    return "; ".join(parts)


def _binding(
    attrs: Mapping[str, Any],
    backgrounds: Mapping[str, Any],
    sid: str,
    state: str,
) -> tuple[dict[str, Any], Mapping[str, Any]]:
    plan = _mapping(attrs.get("постановка_фонов"), "постановка_фонов")
    if plan.get("version") != VERSION:
        raise SourceError("постановка_фонов: требуется version=2")
    code = _text(plan.get("фон"), "постановка_фонов.фон")
    bg = _mapping(backgrounds.get(code), f"фон {code}")
    if bg.get("background_plan_version") != VERSION:
        raise SourceError(f"фон {code}: требуется background_plan_version=2")
    location = _text(plan.get("location_id"), "постановка_фонов.location_id")
    key = _text(plan.get("source_key"), "постановка_фонов.source_key")
    if bg.get("location_id") != location or bg.get("source_key") != key:
        raise SourceError(f"фон {code}: stale/mismatched location_id/source_key")
    passport = _mapping(attrs.get("паспорт_локации"), "паспорт_локации")
    if passport.get("id") != location:
        raise SourceError("паспорт_локации.id не совпадает с принятой локацией фона")
    row = _one_row(plan, sid, "постановка_фонов")
    coverage = bg.get("покрытие")
    if not isinstance(coverage, list):
        raise SourceError(f"фон {code}: отсутствует покрытие")
    accepted = [v for v in coverage if isinstance(v, Mapping) and v.get("shot_id") == sid]
    if len(accepted) != 1 or accepted[0] != row:
        raise SourceError(f"фон {code}: покрытие шота не совпадает с принятой карточкой")
    view_id = _text(row.get(state), f"фон.{state}")
    views = bg.get("виды")
    if not isinstance(views, list) or not views:
        raise SourceError(f"фон {code}: отсутствуют принятые виды")
    ids = [v.get("id") if isinstance(v, Mapping) else None for v in views]
    if any(not isinstance(v, str) or not re.fullmatch(r"v\d{2,}", v) for v in ids) or len(set(ids)) != len(
        ids
    ):
        raise SourceError(f"фон {code}: неверные/повторные id видов")
    if view_id not in ids:
        raise SourceError(f"фон {code}: неизвестный вид {view_id}")
    index = ids.index(view_id)
    sheet = index // 4 + 1
    # Identical to location_sheets ordering; a real accepted view never selects
    # the repeated padding slots of the final short sheet.
    binding = {
        "background_code": code,
        "location_id": location,
        "source_key": key,
        "view_id": view_id,
        "sheet_code": code if sheet == 1 else f"{code}-s{sheet:02d}",
        "panel": index % 4 + 1,
        "position": POSITIONS[index % 4],
    }
    return binding, views[index]


def _render(template: str, values: Mapping[str, str]) -> str:
    if not isinstance(template, str) or not template.strip():
        raise SourceError("отсутствует текст шаблона")
    found = set(_TOKEN.findall(template))
    if found != PLACEHOLDERS:
        raise SourceError(
            f"шаблон: неверные переменные (пропущены {sorted(PLACEHOLDERS - found)}, неизвестны {sorted(found - PLACEHOLDERS)})"
        )
    text = _TOKEN.sub(lambda m: values[m.group(1)], template).strip()
    if len(text) > MAX_PROMPT_CHARS:
        raise SourceError(
            f"промпт {len(text)} символов превышает {MAX_PROMPT_CHARS}; обязательные факты не обрезаны"
        )
    return text


def _endpoint(
    shot: Mapping[str, Any],
    attrs: Mapping[str, Any],
    camera: Mapping[str, Any],
    characters: Mapping[str, Any],
    backgrounds: Mapping[str, Any],
    template: str,
    state: str,
    appearance: Mapping[str, str],
) -> dict[str, Any]:
    from app.services.plan_cinema.shot_endpoint_state import endpoint_shot, world_text

    try:
        shot = endpoint_shot(shot, attrs, state)
    except ValueError as exc:
        raise SourceError(str(exc)) from exc
    appearance = _appearance_map(shot, characters)
    endpoint = _mapping(camera.get(f"камера_{state}"), f"камера_{state}")
    visible = _visible(endpoint, characters, appearance)
    binding, view = _binding(attrs, backgrounds, str(shot["id"]), state)
    angle = _mapping(endpoint.get("ракурс"), "камера.ракурс")
    camera_text = "; ".join(
        [
            "Положение: " + _text(endpoint.get("положение"), "камера.положение"),
            "Высота: " + _text(endpoint.get("высота"), "камера.высота"),
            "Крупность: " + _text(endpoint.get("крупность"), "камера.крупность"),
            "Фокус: " + _text(endpoint.get("фокус"), "камера.фокус"),
            *[
                key + ": " + _text(angle.get(key), "ракурс." + key)
                for key in ("горизонтальный", "вертикальный", "показ")
            ],
        ]
    )
    if visible:
        people = "; ".join(
            f"{v['code']}: экранное положение {v['position']}; видимость {v['visibility']}" for v in visible
        )
        people += ". Показывать только перечисленные видимые части; не добавлять остальных людей и невидимые части фигур."
        # Места в декорации («кто где») и позы берём из данных шота: без них модель
        # ставит людей куда попало, хотя в карточке кадра всё указано.
        identities = [str(row["код"]) for row in endpoint["видимые_персонажи"]]
        try:
            places = world_text(shot, identities)
        except ValueError as exc:
            raise SourceError(str(exc)) from exc
        if places:
            people = "Кто где по декорации: " + places + ". " + people
        emotions = str(shot.get("эмоции") or "").strip()
        if emotions:
            people += " Эмоции: " + emotions
        refs = (
            "Внешность каждого видимого персонажа — только его референс: "
            + ", ".join(v["code"] for v in visible)
            + ". "
        )
    else:
        people = "Никого. Не изображать людей, части тела, человеческие силуэты, тени или отражения."
        refs = "Референсы персонажей не использовать. "
    refs += f"Использовать только {binding['sheet_code']}, панель {binding['panel']} ({binding['position']}), вид {binding['view_id']}; не переносить сетку и соседние панели в изображение."
    view_camera = _mapping(view.get("камера"), "вид.камера")
    bg_text = "; ".join(
        [
            f"{binding['background_code']}, локация {binding['location_id']}, вид {binding['view_id']}",
            "Состояние декорации: " + _text(view.get("состояние"), "вид.состояние"),
            "Принятый вид: " + _text(view.get("описание"), "вид.описание"),
            *[
                key + ": " + _text(view_camera.get(key), "вид.камера." + key)
                for key in ("положение", "высота", "направление", "крупность")
            ],
        ]
    )
    values = {
        "кадр_id": str(shot["id"]),
        "состояние": ("СТАРТ" if state == "начало" else "КОНЕЦ")
        + ": один неподвижный снимок ровно этого состояния. Не объединять начало и конец, движение, переход или монтаж в одной картинке.",
        "камера": camera_text,
        "цель": _text(endpoint.get("цель"), "камера.цель"),
        "пространство": str(endpoint.get("видимое_пространство") or "").strip(),
        "персонажи": people,
        "фон": bg_text,
        "референсы": refs,
    }
    values = {key: _substitute(value, appearance) for key, value in values.items()}
    allowed = {person["code"] for person in visible}
    mentioned = set(_CODE.findall("\n".join(values.values())))
    unknown = mentioned - set(characters)
    if unknown:
        raise SourceError(f"текст принятой камеры/вида упоминает неизвестные коды: {sorted(unknown)}")

    # A summons owner, an off-screen addressee or a person explicitly outside
    # the crop is context, not another visible body. Keep the accepted wording
    # intact and annotate its role instead of deleting scene facts by regex.
    contextual = mentioned - allowed
    context_mentions = []
    if contextual:
        for key, value in list(values.items()):
            codes = sorted(set(_CODE.findall(value)) & contextual)
            if not codes:
                continue
            context_mentions.append({"field": key, "codes": codes, "text": value})
            values[key] = _CODE.sub(
                lambda match: (
                    match.group() + " (внекадровое упоминание; человека не изображать)"
                    if match.group() in contextual
                    else match.group()
                ),
                value,
            )
        values["персонажи"] += (
            " В описаниях есть внекадровые упоминания: "
            + ", ".join(sorted(contextual))
            + ". Это только контекст, владельцы предметов, адресаты или ориентиры; "
            "не добавлять их фигуры, части тела, силуэты, тени, отражения и референсы. "
            "Состав изображения определяется исключительно списком видимых персонажей выше."
        )
    prompt = _render(_substitute(template, appearance), values)
    final_codes = set(_CODE.findall(prompt))
    unknown = final_codes - set(characters)
    if unknown:
        raise SourceError(f"итоговый промпт упоминает неизвестные коды: {sorted(unknown)}")
    invented = final_codes - allowed - contextual
    if invented:
        raise SourceError(f"шаблон добавляет персонажей вне принятой камеры: {sorted(invented)}")
    return {
        "prompt": prompt,
        "visible_characters": visible,
        "background": binding,
        "context_mentions": context_mentions,
    }


def build_card(
    shot: Mapping[str, Any],
    attrs: Mapping[str, Any],
    characters: Mapping[str, Any],
    backgrounds: Mapping[str, Any],
    template: str,
    *,
    scene_uuid: str = "",
    scene_number: int = 0,
) -> dict[str, Any]:
    """Clone one raw card and compile independent start/end; never mutate inputs."""
    del scene_uuid, scene_number  # Explicit call compatibility; not image facts.
    card = copy.deepcopy(dict(shot))
    contract: dict[str, Any] = {
        "version": VERSION,
        "status": "blocked",
        "reasons": [],
        "source_fingerprint": source_fingerprint(shot, attrs, characters, backgrounds),
        "start": None,
        "end": None,
    }
    try:
        from app.services.plan_cinema.shot_camera import camera_plan_from_attrs

        sid = _text(shot.get("id"), "shot.id")
        try:
            plan = camera_plan_from_attrs(attrs, registry=list(characters.values()))
        except ValueError as exc:
            raise SourceError(str(exc)) from exc
        camera = _one_row(plan, sid, "съемка")
        background_plan = _mapping(attrs.get("постановка_фонов"), "постановка_фонов")
        background = _mapping(backgrounds.get(str(background_plan.get("фон") or "")), f"фон {background_plan.get('фон')}")
        if (background_plan.get("camera_source_key") != plan["source_key"]
                or plan["source_key"] not in (background.get("camera_source_keys") or [])):
            raise SourceError("Фоны: stale/missing camera_source_key; перезапустите Фоны после Шотов")
        if _unsupported_layout(shot, camera):
            contract.update(
                status="skipped_unsupported_layout",
                reasons=["Явная многопанельная композиция не поддерживается генератором одного кадра"],
            )
        else:
            appearance = _appearance_map(shot, characters)
            contract["start"] = _endpoint(
                shot, attrs, camera, characters, backgrounds, template, "начало", appearance
            )
            contract["end"] = _endpoint(
                shot, attrs, camera, characters, backgrounds, template, "конец", appearance
            )
            contract["status"] = "ready"
    except SourceError as exc:
        contract.update(status="blocked", reasons=[str(exc)], start=None, end=None)
    card["image_prompt_v2"] = contract
    if contract["status"] == "ready":
        card["промт_картинки"] = contract["start"]["prompt"]
        card["промт_картинки_конец"] = contract["end"]["prompt"]
        card["панель_фона"] = contract["start"]["background"]["panel"]
    else:
        # Legacy consumers must not accidentally render a previous prompt.
        for key in ("промт_картинки", "промт_картинки_конец", "промт_старт", "промт_конец", "промт"):
            card[key] = ""
        card["панель_фона"] = 0
    return card


def build_project(
    scenes: Sequence[Any],
    characters: Mapping[str, Any],
    backgrounds: Mapping[str, Any],
    template: str,
) -> dict[str, Any]:
    """Compile every active nested shot and account for each original ID/status."""
    entries = []
    all_ids: list[str] = []
    for scene in scenes:
        _uuid, _number, attrs = _scene_parts(scene)
        all_ids.extend(
            str(s.get("id") or "")
            for s in attrs.get("кадры", [])
            if isinstance(s, Mapping) and s.get("активен") is not False
        )
    duplicates = {sid for sid, count in Counter(all_ids).items() if count > 1}
    counts = {"ready": 0, "blocked": 0, "skipped": 0}
    for scene in scenes:
        uuid, number, attrs = _scene_parts(scene)
        cards = []
        for shot in attrs.get("кадры", []):
            if not isinstance(shot, Mapping):
                raise SourceError(f"сцена {uuid}: исходный кадр не объект")
            if shot.get("активен") is False:
                cards.append(copy.deepcopy(dict(shot)))
                continue
            card = build_card(
                shot, attrs, characters, backgrounds, template, scene_uuid=uuid, scene_number=number
            )
            if not uuid or str(shot.get("id") or "") in duplicates:
                card["image_prompt_v2"].update(
                    status="blocked",
                    reasons=["пустой scene_uuid или повтор shot_id в проекте"],
                    start=None,
                    end=None,
                )
                for key in ("промт_картинки", "промт_картинки_конец", "промт_старт", "промт_конец", "промт"):
                    card[key] = ""
                card["панель_фона"] = 0
            status = card["image_prompt_v2"]["status"]
            counts["skipped" if status == "skipped_unsupported_layout" else status] += 1
            cards.append(card)
        entries.append({"scene_uuid": uuid, "scene_number": number, "cards": cards})
    status = "blocked" if counts["blocked"] or not sum(counts.values()) else "ready"
    return {
        "version": VERSION,
        "entries": entries,
        "counts": counts,
        "status": status,
        "source_fingerprint": fingerprint_sources(scenes, characters, backgrounds, template),
    }
