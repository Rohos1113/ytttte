"""Deterministic 2x2 sheets from the accepted, ordered views of one location."""
from __future__ import annotations

import re
from typing import Any

POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")

SHEET_RULES = (
    "Generate ONE image: a 2x2 grid of four equal panels — four camera angles of THE SAME set.\n"
    "The attached reference image is the basis for all four angles: keep its architecture, walls, "
    "doors, windows, furniture, object identity, count, shape, size and fixed positions.\n"
    "Read the attached reference according to its explicit reference instruction, not its file name. "
    "Never copy a reference grid or an overhead plan into an output panel. Each panel uses EXACTLY "
    "its specified camera height, direction, angle and framing below; do not force eye-level or a "
    "different view merely to make panels look different. All cameras observe the same fixed room.\n"
    "Objects must NOT move, disappear, appear, rotate, change size, change colour or change shape "
    "without an explicit reason stated in that panel (a required state/light change). A changed state "
    "is not permission to redesign the room.\n"
    "EVERY PANEL IS EMPTY: never draw, mention or name any person, their code or their clothing. "
    "Each panel lists FREE PLACES: areas that must stay free and visible for someone to stand in. "
    "Nothing may occupy those places — no furniture, props, walls, doors or decorative objects — and "
    "each free place must keep its stated screen side (left, centre, right) and depth (foreground or "
    "further from camera). Render what stands BEHIND and AROUND each free place exactly as the panel "
    "states, so the whole area behind the place is visible.\n"
    "Each panel shows only its own listed camera angle; do not combine angles inside one panel and do "
    "not add panels, captions, borders, decorative text or people.\n"
    "Bracketed labels name fixed physical sides/ends of this location; they are not screen left/right "
    "and must not be rendered as text in the image."
)

CAMERA_LABELS = (("camera position", "положение"), ("height", "высота"),
                 ("direction", "направление"), ("framing", "крупность"))

_SIDES = (("правее центра", "right of centre"), ("левее центра", "left of centre"),
          ("правого края", "right edge"), ("левого края", "left edge"),
          ("справа", "right side"), ("слева", "left side"),
          ("в центре", "centre"), ("по центру", "centre"))

# В промте фона персонажей нет вообще: ни коды, ни имена, ни части тела.
_PERSON_RE = re.compile(
    r"\b(?:c\d{2,}|аделфус\w*|отец|отца|отцом|мать|матери|матерью|сын|сына|сыном|"
    r"родител\w*|фигур\w*|персонаж\w*|плеч\w*|рук\w*|лиц\w*|ступн\w*|затыл\w*)\b",
    re.IGNORECASE,
)


def _clean_text(value: Any, *, keep_direction: bool = False) -> str:
    """Убрать из текста шота всё, что называет персонажа.

    Остаются только указания на место, мебель и направление камеры. ``keep_direction``
    оставляет фразу «объектив направлен …» — это часть камеры, а не человек.
    """
    text = str(value or "").replace("За ними", "В глубине").replace("ними", "")
    direction = ""
    if keep_direction and "объектив направлен" in text.lower():
        start = text.lower().find("объектив направлен")
        direction = text[start:].strip().rstrip(".")
        text = text[:start]
    kept = []
    for part in re.split(r"[;.]", text):
        pieces = []
        for piece in re.split(r",(?!\d)", part):
            piece = piece.strip()
            if not piece or _PERSON_RE.search(piece):
                continue
            pieces.append(piece)
        if pieces:
            kept.append(", ".join(pieces))
    body = "; ".join(kept)
    if direction and body:
        return f"{direction}; {body}"
    return direction or body


def _place_side(place: str) -> str:
    """Сторона и глубина свободного места без единого упоминания персонажа."""
    low = (place or "").lower()
    parts = []
    for key, label in _SIDES:
        if key in low:
            parts.append(label)
            break
    if "переднем плане" in low or "ближе" in low:
        parts.append("foreground")
    elif "глубже" in low:
        parts.append("further from camera")
    return ", ".join(parts)


def _free_places_text(start: dict[str, Any]) -> str:
    """Свободные места: только сторона и глубина, без описания человека."""
    places = []
    for char in start.get("видимые_персонажи") or []:
        if not isinstance(char, dict):
            continue
        side = _place_side(str(char.get("положение") or ""))
        if side:
            places.append(side)
    if not places:
        return ""
    space = _clean_text(start.get("видимое_пространство")).rstrip(".")
    text = "FREE PLACES (empty; nothing may occupy them): " + "; ".join(places) + "."
    if space:
        text += " Behind and around those places: " + space + "."
    return text


_ANGLE_EN = {
    "спереди слева три четверти": "front-left three-quarter",
    "спереди справа три четверти": "front-right three-quarter",
    "сзади слева три четверти": "rear-left three-quarter",
    "сзади справа три четверти": "rear-right three-quarter",
    "на уровне объекта": "at subject level",
    "прямой обзор": "direct view",
    "через левое плечо": "over-the-left-shoulder",
    "через правое плечо": "over-the-right-shoulder",
}


def _angle_value(value: Any) -> str:
    text = str(value or "").strip().rstrip(".")
    return _ANGLE_EN.get(text.lower(), text)


def _angle_text(view: dict[str, Any], shot: dict[str, Any] | None = None) -> str:
    """Реальный ракурс: камера шота из «Камеры» дословно, иначе камера вида из плана."""
    raw_camera = view.get("камера")
    camera: dict[str, Any] = raw_camera if isinstance(raw_camera, dict) else {}
    if isinstance(shot, dict) and shot:
        if shot.get("_camera_source") == "shots.съемка":
            state = str(shot.get("_camera_state") or "начало")
            endpoint = shot.get(f"камера_{state}") or {}
            parts = [f"shot {shot.get('shot_id')}, framing: {endpoint.get('крупность', '')}"]
            for label, key in (("camera position", "положение"), ("height", "высота"),
                               ("direction", "цель"), ("focus", "фокус")):
                if endpoint.get(key):
                    parts.append(f"{label}: {endpoint[key]}")
            angle = endpoint.get("ракурс") or {}
            if angle:
                parts.append("angle: " + "; ".join(str(value) for value in angle.values()))
            return "; ".join(parts)
        raw_start = shot.get("камера_начало")
        start: dict[str, Any] = raw_start if isinstance(raw_start, dict) else {}
        parts = []
        if shot.get("крупность"):
            parts.append(f"shot {shot.get('shot_id')}, framing: {shot.get('крупность')}")
        position = _clean_text(start.get("положение")) or _clean_text(camera.get("положение"))
        if position:
            parts.append(f"camera position: {position}")
        height = _clean_text(start.get("высота")) or _clean_text(camera.get("высота"))
        if height:
            parts.append(f"height: {height}")
        target = _clean_text(start.get("цель"), keep_direction=True)
        if target:
            parts.append(f"target: {target}")
        raw_race = shot.get("ракурс")
        race: dict[str, Any] = raw_race if isinstance(raw_race, dict) else {}
        race_text = "; ".join(filter(None, (_angle_value(v) for v in race.values())))
        if race_text:
            parts.append(f"angle: {race_text}")
        places = _free_places_text(start)
        if places:
            parts.append(places)
        if parts:
            return "; ".join(parts).replace("..", ".")
    parts = []
    for label, key in CAMERA_LABELS:
        value = _clean_text(camera.get(key))
        if value:
            parts.append(f"{label}: {value}")
    return "; ".join(parts).replace("..", ".")

# Audited against these accepted passport/source revisions, not inferred from a
# location name or from screen-left/right. Unknown revisions fail before any paid
# request rather than guessing. Tuple order: plan-top, bottom, right, left axes.
# Values name existing landmarks, not objects to add to the shot.
_AUDITED_LANDMARK_AXES: dict[str, tuple[str, tuple[str, str, str, str]]] = {
    "adelfus_house": ("121566a58e645ad0ad8707aa7598dd69b55a34bfe06c36bcffd8a349133cc30a",
        ("bedroom end", "front-entrance end", "kitchen-fixture side", "dining-table and sideboard side")),
    "store": ("102b6a16f1c9901379a15fe4763dba9a0b66715904fcadeb2341d1d92d98a0d0",
        ("rear-stock wall end", "street-entrance end", "long-counter side", "goods-shelving side")),
    "adelfus_house_entrance": ("ae92e4ce4d666323b7454e10e278ae2a11ca9f9f86414c8e832b5c2c986faece",
        ("house-facade end", "paved-street end", "facade-window side", "facade-bench side")),
    "recruitment_hall": ("91c344190f07d228c29387471ec29019f7b33d2e38d936f0fa7871040f6fb3a9",
        ("inspection-table and assignment-board end", "main-entrance end", "separate-exit-door side", "barred-window and radiator side")),
    "recruitment_exit": ("d8e9d66d60d42c2c1f0f9278fcc19df8d46e58c0acd72348502dbfdd76f31dbc",
        ("recruitment-building boundary", "road boundary opposite recruitment building", "perimeter opposite drainage-gutter and bench side", "drainage-gutter and bench side")),
    "truck_bed": ("3bc016db3cb14d4308eb8960e068df2d78bdd54211727e31ec660bc06868bdc9",
        ("cab end", "rear-tailgate end", "bench side on the right when facing the cab", "bench side on the left when facing the cab")),
    "spaceport_platform": ("c139c6f95e516f7623f7abb5aa003398f81d5d68b884cabb2fee2a2eeff94f30",
        ("closed-hangar boundary", "fence boundary opposite closed hangar", "spacecraft side", "sliding-gate and truck-cab side")),
    "adelfus_gennedius_cabin": ("86f6572f92b7bdf0566a9789a9fce30436775b29180a4dd962452cf3d257bf30",
        ("wardrobe and table end", "corridor-door end", "Gennedius-berth side", "Adelfus-berth side")),
    "ship_corridor": ("28d3d8b1063a69194706afcbf6387669365346dd48168afd4b61e035f17298b8",
        ("main-double-pressure-door end", "residential-entry end", "mess-hall and infirmary side", "kitchen and storage-hatch side")),
    "ship_central_compartment": ("927097123d5a7893ae57b6556753792f2bb8d1197fd0ce5cc212b27e3343c03b",
        ("officer-platform end", "residential-deck entrance end", "fire-board and first-aid side", "utility-cupboard side")),
    "ship_dining_room": ("92600fa358ff7609084c43bd8cd1105a90ff15c2cf44fdebb36bb8e990e2fd7c",
        ("serving-counter end", "main-entrance end", "floor-plan right-table-column side", "floor-plan left-table-column side")),
    "lower_deck_shooting_range": ("a120bf100fb7cbb3004f043c437cb239f5f129251b2f9a7118f5bff4e9eb8bfa",
        ("target and backstop end", "main-pressure-door and assembly end", "side opposite the instructor pedestal", "instructor-pedestal side")),
}
_BEARINGS = {
    "north": ("north",), "south": ("south",), "east": ("east",), "west": ("west",),
    "northeast": ("north", "east"), "northwest": ("north", "west"),
    "southeast": ("south", "east"), "southwest": ("south", "west"),
    "north-northeast": ("north", "north", "east"), "north-northwest": ("north", "north", "west"),
    "south-southeast": ("south", "south", "east"), "south-southwest": ("south", "south", "west"),
    "east-northeast": ("east", "east", "north"), "east-southeast": ("east", "east", "south"),
    "west-northwest": ("west", "west", "north"), "west-southwest": ("west", "west", "south"),
}
_BASE = "(?:" + "|".join(sorted(_BEARINGS, key=len, reverse=True)) + ")"
_COMPASS = re.compile(r"\b(?P<bearing>" + _BASE + r")(?P<suffix>ern|wards?|)?\b", re.I)


def landmark_relative_prompt(prompt: str, attrs: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Reword only directional spans, preserving source text and auditable offsets.

    Labels describe physical location axes, never frame-left/frame-right. If the
    location or its accepted revision has no landmark map yet, the prompt is
    returned unchanged — рендер не падает из-за отсутствия таблицы.
    No camera angle, object, count, prop exclusion or state is synthesized.
    """
    matches = list(_COMPASS.finditer(prompt))
    if not matches:
        return prompt, []
    location = str(attrs.get("location_id") or "")
    record = _AUDITED_LANDMARK_AXES.get(location)
    if record is None or record[0] != attrs.get("source_key"):
        return prompt, []
    axes = dict(zip(("north", "south", "east", "west"), record[1], strict=True))
    audit = []
    def replace(match: re.Match[str]) -> str:
        bearing = match["bearing"].lower()
        parts = _BEARINGS[bearing]
        if len(parts) == 1:
            label = axes[parts[0]]
        elif len(parts) == 2:
            label = f"diagonal between the {axes[parts[0]]} and the {axes[parts[1]]}"
        else:
            label = f"diagonal biased toward the {axes[parts[0]]}, also toward the {axes[parts[2]]}"
        # Brackets bind a multiword location label as one adjective/heading;
        # they are prompt notation, explicitly excluded from rendered captions.
        replacement = "[" + label + "]"
        if match["suffix"].lower().startswith("ward"):
            replacement = "toward " + replacement
        audit.append({"start": match.start(), "end": match.end(), "source": match.group(), "replacement": replacement})
        return replacement
    rewritten = _COMPASS.sub(replace, prompt)
    return rewritten, audit


def location_sheets(code: str, attrs: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep IDs and all accepted views; rewrite runtime wording only, never DB.

    The final short sheet repeats its last real view. Repeated panels introduce
    no extra camera/state and explicitly request a duplicate of the real panel.
    """
    if attrs.get("background_plan_version") != 2:
        return [{"code": code, "attrs": dict(attrs)}]
    views = attrs.get("виды")
    if not isinstance(views, list) or not views:
        raise ValueError(f"{code}: нет принятых видов для листов 2×2")
    ids = []
    runtime = {}
    for view in views:
        if not isinstance(view, dict) or not isinstance(view.get("промт"), str) or not view["промт"].strip():
            raise ValueError(f"{code}: неполный промпт вида")
        ids.append(view.get("id"))
    if any(not isinstance(vid, str) or not vid for vid in ids) or len(ids) != len(set(ids)):
        raise ValueError(f"{code}: пустые или повторные id видов")
    for view in views:
        runtime[view["id"]] = landmark_relative_prompt(view["промт"], attrs)
    sheets = []
    for start in range(0, len(views), 4):
        number = start // 4 + 1
        chunk = views[start:start + 4]
        panels = chunk + [chunk[-1]] * (4 - len(chunk))
        sheet_code = code if number == 1 else f"{code}-s{number:02d}"
        blocks = []
        for i, (position, view) in enumerate(zip(POSITIONS, panels, strict=True)):
            heading = f"PANEL {i + 1} ({position}), view {view['id']}: "
            if i >= len(chunk):
                heading += f"repeat PANEL {len(chunk)} exactly — same angle, same objects, same state.\n"
                blocks.append(heading.rstrip())
                continue
            angles = _angle_text(view, (attrs.get("_view_context") or {}).get(str(view["id"])))
            if not angles:
                angles = "camera angle as specified for this panel"
            blocks.append(heading + angles + ".\n" + runtime[view["id"]][0])
        text = SHEET_RULES + "\n\n" + "\n\n".join(blocks)
        mapping = [{"panel": i + 1, "position": position, "view_id": view["id"],
                    "repeated_padding": i >= len(chunk)}
                   for i, (position, view) in enumerate(zip(POSITIONS, panels, strict=True))]
        audit = [{"view_id": view["id"], "replacements": runtime[view["id"]][1]} for view in chunk]
        sheet_attrs = {**attrs, "промт": text, "render_contract": "views_2x2",
                       "appearance_source_prompt": str(attrs.get("промт") or attrs.get("prompt") or ""),
                       "background_sheet_version": 1, "location_code": code,
                       "sheet_number": number, "sheet_panels": mapping,
                       "source_view_ids": [view["id"] for view in chunk],
                       "landmark_rewrite_audit": audit,
                       "место": f"{attrs.get('место') or attrs.get('название') or code} — лист {number}"}
        sheets.append({"code": sheet_code, "attrs": sheet_attrs})
    return sheets


def expand_sheets(
    backgrounds: dict[str, dict[str, Any]],
    view_context: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """``view_context``: код локации → {view_id: шот «Камеры»} — исходная камера шота.

    Без него панель берёт камеру вида из плана «Фонов» (пересказ). С ним панель
    печатает дословную камеру шота и места персонажей из принятой постановки камеры.
    """
    result = {}
    for code, attrs in backgrounds.items():
        ctx = (view_context or {}).get(code) or {}
        if ctx:
            attrs = {**attrs, "_view_context": ctx}
        for sheet in location_sheets(code, attrs):
            if sheet["code"] in result:
                raise ValueError(f"Повтор кода листа {sheet['code']}")
            result[sheet["code"]] = sheet["attrs"]
    return result
