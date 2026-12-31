"""Text-only, hash-bound orientation of a complete two-view location reference.

No image inspection/cropping, object-position inference or project/code special
case. Known mappings are evidence about exact file bytes, not all f16 images.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

# Prior explicit orientation declaration bound to the exact original PNG:
# .tmp/scene1-location-views-20261204/audit-existing-pair-text.md:7-9
# .tmp/scene1-location-views-20261204/render_from_existing_pair.py:39-47
# exports/scene1-existing-location-20261204/01-shots-1-2-3.request.json:2,9
KNOWN_REFERENCE_ORIENTATIONS = {
    "b5f9a378074719042daae0c8326437d2c914f9dd3af5455a8c2d850247555112": {"upper": "north", "lower": "south"},
}
_OPPOSITE = {"north": "south", "south": "north", "east": "west", "west": "east"}
_SCREEN = {
    "north": ("west", "east", "north", "south"),
    "northeast": ("northwest", "southeast", "northeast", "southwest"),
    "east": ("north", "south", "east", "west"),
    "southeast": ("northeast", "southwest", "southeast", "northwest"),
    "south": ("east", "west", "south", "north"),
    "southwest": ("southeast", "northwest", "southwest", "northeast"),
    "west": ("south", "north", "west", "east"),
    "northwest": ("southwest", "northeast", "northwest", "southeast"),
}


def _direction(text: str) -> str | None:
    leading = re.split(r"[:;.\n]", text, maxsplit=1)[0]
    normalized = re.sub(r"[–—_]", "-", leading.lower())
    # Diagonal terms must win over their constituent cardinal words.
    for pattern, direction in (
        (r"north[ -]?west|северо[ -]?запад\w*|\bnw\b", "northwest"),
        (r"north[ -]?east|северо[ -]?восточ\w*|северо[ -]?восток\w*|\bne\b", "northeast"),
        (r"south[ -]?west|юго[ -]?запад\w*|\bsw\b", "southwest"),
        (r"south[ -]?east|юго[ -]?восточ\w*|юго[ -]?восток\w*|\bse\b", "southeast"),
    ):
        if re.search(pattern, normalized):
            return direction
    found = set()
    for pattern, direction in ((r"\bnorth\b|\bсевер\w*|\bn\b", "north"), (r"\bsouth\b|\bюг\w*|\bюж\w*|\bs\b", "south"),
                               (r"\beast\b|\bвосток\w*|\bвосточ\w*|\be\b", "east"), (r"\bwest\b|\bзапад\w*|\bw\b", "west")):
        if re.search(pattern, normalized):
            found.add(direction)
    return next(iter(found)) if len(found) == 1 else None


_LEADING_SIDE_PREFIX = re.compile(
    # A lens-tilt adverb may precede the cardinal phrase ("Вниз и на восток…").
    # It describes camera pitch; the first following cardinal remains the
    # horizontal/side direction.
    r"^\s*(?:(?:вниз|вверх|сверху|снизу|прямо)(?:\s+и)?\s+)?"
    r"(?:по-прежнему\s+на|по|на|к|в)\s+",
    re.IGNORECASE,
)
_LEADING_DIRECTION = re.compile(
    r"(?P<northwest>north[ -]?west|северо[ -]?запад\w*|\bnw\b)"
    r"|(?P<northeast>north[ -]?east|северо[ -]?восточ\w*|северо[ -]?восток\w*|\bne\b)"
    r"|(?P<southwest>south[ -]?west|юго[ -]?запад\w*|\bsw\b)"
    r"|(?P<southeast>south[ -]?east|юго[ -]?восточ\w*|юго[ -]?восток\w*|\bse\b)"
    r"|(?P<north>\bnorth\b|\bсевер\w*|\bn\b)"
    r"|(?P<south>\bsouth\b|\bюг\w*|\bюж\w*|\bs\b)"
    r"|(?P<east>\beast\b|\bвосток\w*|\bвосточ\w*|\be\b)"
    r"|(?P<west>\bwest\b|\bзапад\w*|\bw\b)",
    re.IGNORECASE,
)


def _leading_side_direction(text: str) -> str | None:
    """First cardinal in an explicit leading camera phrase, offsets included.

    "На север с небольшим отклонением к востоку" uses the north panel; the
    offset describes the lens angle, not another side. Subject-relative or
    non-directional phrases ("На персонажа у двери", "Вниз…") stay unknown.
    """
    leading = re.split(r"[:;.\n]", str(text or ""), maxsplit=1)[0]
    prefix = _LEADING_SIDE_PREFIX.match(leading)
    if prefix is None:
        return None
    rest = leading[prefix.end():]
    match = _LEADING_DIRECTION.search(rest)
    if match is None:
        return None
    return match.lastgroup


def canonical_orientations(location: Mapping[str, Any], *, strict: bool = False) -> dict[str, str]:
    """Return explicit upper/lower facing directions, never read object compass words."""
    mapping = location.get("view_orientations")
    if mapping is not None and not (isinstance(mapping, Mapping) and not mapping):
        if not isinstance(mapping, Mapping) or set(mapping) != {"upper", "lower"}:
            raise ValueError("location orientation: view_orientations requires upper/lower")
        result = {key: str(value).lower() for key, value in mapping.items()}
        if any(direction not in _OPPOSITE for direction in result.values()) or _OPPOSITE[result["upper"]] != result["lower"]:
            raise ValueError("location orientation: two views must have explicit opposite cardinal directions")
        return result
    prompt = str(location.get("prompt") or "")
    result = {}
    for panel in ("upper", "lower"):
        # Only a direct declaration of where the PANEL LOOKS, not a south-wall
        # object named elsewhere in its scene description.
        header = re.search(rf"\b{panel}(?:\s+(?:panel|frame))?\s*:\s*([^.;\n]*)", prompt, re.IGNORECASE)
        clause = header.group(1) if header else ""
        match = re.match(
            r"(?:(?:the\s+)?camera\s+)?(?:at\s+the\s+(?:north|south|east|west)\s+end\s*,?\s*)?"
            r"(?:looks?|looking|faces?|facing)\s+(?:toward\s+)?(?:the\s+)?(north|south|east|west)\b",
            clause, re.IGNORECASE,
        )
        if not match:
            match = re.search(rf"\b{panel}\s+(?:panel|frame)\s+(?:looks?|faces?)\s+(?:toward\s+)?(?:the\s+)?(north|south|east|west)\b", prompt, re.IGNORECASE)
        if match:
            result[panel] = match.group(1).lower()
    if len(result) == 2:
        if _OPPOSITE[result["upper"]] != result["lower"]:
            raise ValueError("location orientation: declared views are not opposite")
        return result
    known = KNOWN_REFERENCE_ORIENTATIONS.get(str(location.get("sha256") or "").lower())
    if known:
        return dict(known)
    if strict:
        raise ValueError("location orientation: upper/lower cardinal mapping is not established for this reference")
    return {}


def location_view_side(location: Mapping[str, Any], camera_endpoint: Mapping[str, Any]) -> str | None:
    """Which cardinal side's panel this camera uses; None if it cannot be known.

    The chain matches frames by the side of the location they actually use:
    north/south for the two-view sheet (diagonals inherit the panel they select
    via the same leading-direction rule), and east/west for an exact lateral
    camera. An oblique, unparsed direction has no single side and must not be
    guessed.
    """
    if not isinstance(location, Mapping) or location.get("layout") != "two_views_9x16":
        return None
    try:
        orientations = canonical_orientations(location)
    except ValueError:
        return None
    raw = str(camera_endpoint.get("направление") or camera_endpoint.get("цель") or "").strip()
    direction = _direction(raw)
    if direction is None:
        direction = _leading_side_direction(raw)
    if direction is None:
        return None
    selected = next((panel for panel, facing in orientations.items() if facing in direction), None)
    return orientations[selected] if selected is not None else direction


def location_view_text(location: Mapping[str, Any], camera_endpoint: Mapping[str, Any], *, strict: bool = False, compact: bool = False) -> str:
    """Select textually; the complete original remains attached, never a crop.

    Screen compass labels describe axes, not visibility of specific furniture.
    Oblique framing needs its own camera projection: never inherit panel sides.
    """
    if location.get("layout") != "two_views_9x16":
        if strict:
            raise ValueError("location orientation: a perspective two-view source is required, not top-down")
        return ""
    orientations = canonical_orientations(location, strict=strict)
    raw_direction = str(camera_endpoint.get("направление") or camera_endpoint.get("цель") or "").strip()
    direction = _direction(raw_direction)
    if not orientations or (direction is None and not (compact and raw_direction)):
        if strict:
            raise ValueError("location orientation: current camera direction is not explicit")
        return ""
    selected = next((panel for panel, facing in orientations.items() if direction is not None and facing in direction), None)
    if compact:
        # Historical keyword retained for callers; never emit compass shorthand.
        names = {"north": "север", "south": "юг", "east": "восток", "west": "запад",
                 "northeast": "северо-восток", "northwest": "северо-запад",
                 "southeast": "юго-восток", "southwest": "юго-запад"}
        declarations = []
        for panel, label in (("upper", "верхнем"), ("lower", "нижнем")):
            facing = orientations[panel]
            left, right, far, near = _SCREEN[facing]
            declarations.append(
                f"На {label} изображении взгляд направлен на {names[facing]}: "
                f"{names[left]} слева, {names[right]} справа, {names[far]} в глубине, {names[near]} ближе к зрителю.")
        if direction is None:
            # An audited reference mapping does not disappear when the shot uses
            # an oblique or subject-relative direction outside the eight sectors.
            # Preserve that direction instead of inventing exact screen axes.
            return ("ОРИЕНТАЦИЯ РЕФЕРЕНСА ЛОКАЦИИ. " + " ".join(declarations)
                    + " Направление камеры этого кадра из Шота: " + raw_direction
                    + " Использовать полное исходное описание камеры; точные экранные стороны "
                    "не выводятся из направлений панелей референса.")
        support = ({"upper": "Ориентир — верхнее изображение.", "lower": "Ориентир — нижнее изображение."}.get(selected or "")
                   or "Ориентиры — оба изображения; точного бокового вида среди них нет.")
        left, right, far, near = _SCREEN[direction]
        return ("ОРИЕНТАЦИЯ РЕФЕРЕНСА ЛОКАЦИИ. " + " ".join(declarations) + " " + support
                + f" Камера этого кадра смотрит на {names[direction]}: {names[left]} слева, {names[right]} справа, "
                + f"{names[far]} в глубине, {names[near]} ближе к камере. "
                + "Использовать проекцию камеры кадра, а не расположение на панелях референса. "
                + "Стороны света сами по себе не определяют видимость, перекрытия и экранные места объектов.")
    if direction is None:
        return ""
    selection = f"PRIMARY SOURCE: {selected.upper()} panel." if selected else "Use BOTH upper and lower panels to identify the side-wall view; neither is an exact lateral camera."
    declarations = []
    for panel, facing in orientations.items():
        left, right, far, near = _SCREEN[facing]
        declarations.append(f"{panel.upper()} panel faces {facing.upper()}: screen-left={left.upper()}, screen-right={right.upper()}, far={far.upper()}, near={near.upper()}")
    left, right, far, near = _SCREEN[direction]
    return (selection + " Full original image stays attached; do not crop or reproduce its two-panel layout. "
            + "; ".join(declarations) + ". Current camera faces " + direction.upper()
            + f": screen-left axis={left.upper()}, screen-right axis={right.upper()}, forward={far.upper()}, behind={near.upper()}. "
            + "Keep physical cardinal positions fixed; reproject objects from the requested camera, not by copying panel screen sides. "
            + "These axes do not prove any object's visibility, occlusion or precise screen position.")
