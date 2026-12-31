"""Deterministic consistency checks for plan_cinema registries and layers.

The LLM integrity pass judges meaning; this module catches mechanical conflicts
that must not depend on model attention: records referenced but absent,
records present but never referenced, scene composition mismatches, dialogue
coverage and location bindings.  ``scan`` only reads; ``reconcile`` applies
conservative fixes (archive instead of hard delete, add only from data that is
already present in the project).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.models import Entity
from app.services.db_v2 import entity_is_archived
from app.services.plan_cinema import apply, shot_inputs

_CHARACTER = re.compile(r"c\d{2,}")
_ITEM = re.compile(r"p\d{2,}")
_CHARACTERS_IN_TEXT = re.compile(r"\bc\d{2,}\b")
_ITEMS_IN_TEXT = re.compile(r"\bp\d{2,}\b")
_VARIATION = re.compile(r"вариаци\w*\s+(c\d{2,})", re.IGNORECASE)


def _text(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _norm(value: Any) -> str:
    return _text(value).casefold()


def _slug(value: Any, limit: int = 36) -> str:
    cleaned = re.sub(r"[^0-9A-Za-zА-Яа-яЁё_-]+", "_", _text(value)).strip("_")
    return cleaned[:limit] or "x"


def _hash(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:8]


def _numeric(code: Any) -> int:
    digits = re.sub(r"\D", "", str(code or ""))
    return int(digits) if digits else 0


def _plan_path(project: Any) -> Path:
    return Path(project.data_dir) / "spatial-layout-v1.json"


def _load_plan(project: Any) -> Mapping[str, Any]:
    path = _plan_path(project)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    plan = raw.get("plan") if isinstance(raw, Mapping) else None
    return plan if isinstance(plan, Mapping) else {}


def _write_plan(project: Any, plan: Mapping[str, Any]) -> bool:
    path = _plan_path(project)
    if not path.is_file():
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False
    current = raw.get("plan")
    if json.dumps(current, ensure_ascii=False, sort_keys=True) == json.dumps(
        plan, ensure_ascii=False, sort_keys=True
    ):
        return False
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    backup = path.with_name(f"{path.name}.bak_integrity_{stamp}")
    try:
        backup.write_bytes(path.read_bytes())
    except OSError:
        return False
    raw["plan"] = dict(plan)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return True


def _space_artifact_path(project: Any) -> Path | None:
    try:
        from app.services.plan_cinema import nodes

        spec = nodes._BY_KIND.get("space")  # noqa: SLF001 - same group package
        if spec is None:
            return None
        return apply.artifact_path(project, spec.node_id, "space_frames.json")
    except Exception:  # noqa: BLE001 - missing artifact is a normal state
        return None


def _space_scenes(project: Any) -> Mapping[str, Any]:
    path = _space_artifact_path(project)
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    scenes = data.get("сцены") if isinstance(data, Mapping) else None
    return scenes if isinstance(scenes, Mapping) else {}


def _remap_codes(value: Any, mapping: Mapping[str, str]) -> Any:
    """Replace pNN codes in strings and mapping keys in one simultaneous pass."""
    if not mapping:
        return value
    codes = sorted(mapping, key=len, reverse=True)
    pattern = re.compile(
        r"(?<![0-9A-Za-z_])("
        + "|".join(re.escape(code) for code in codes)
        + r")(?![0-9A-Za-z_])"
    )

    def replace(match: re.Match[str]) -> str:
        return mapping.get(match.group(1), match.group(1))

    def walk(node: Any) -> Any:
        if isinstance(node, str):
            return pattern.sub(replace, node)
        if isinstance(node, Mapping):
            rows: dict[Any, Any] = {}
            for key, item in node.items():
                new_key = pattern.sub(replace, key) if isinstance(key, str) else key
                rows[new_key] = walk(item)
            return rows
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    return walk(value)


async def _apply_item_code_remap(
    session: Any,
    project: Any,
    mapping: Mapping[str, str],
) -> tuple[int, bool]:
    """Apply one item-code map to shots/scenes and to the space artifact."""
    if not mapping:
        return 0, False
    frames = await apply.load_scenes(session, project)
    frames_changed = 0
    for frame in frames:
        attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
        if not attrs:
            continue
        new_attrs = _remap_codes(attrs, mapping)
        patch = {
            key: new_attrs[key]
            for key in new_attrs
            if key in attrs and new_attrs.get(key) != attrs.get(key)
        }
        if patch:
            await apply.write_scene_attrs(session, project, str(frame.uuid), patch)
            frames_changed += 1
    space_changed = False
    path = _space_artifact_path(project)
    if path is not None and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if data is not None:
            new_data = _remap_codes(data, mapping)
            if new_data != data:
                path.with_name(path.name + ".before_remap").write_bytes(
                    path.read_bytes()
                )
                temporary = path.with_name(f"{path.name}.tmp")
                temporary.write_text(
                    json.dumps(new_data, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                temporary.replace(path)
                space_changed = True
    await session.flush()
    return frames_changed, space_changed


def _cards(attrs: Mapping[str, Any], number: int, space: Mapping[str, Any]) -> list[Any]:
    cards = attrs.get(shot_inputs.SPACE_ATTR)
    if isinstance(cards, list) and cards:
        return cards
    entry = space.get(str(number))
    if isinstance(entry, Mapping):
        cards = entry.get("кадры") or entry.get("карточки") or []
    elif isinstance(entry, list):
        cards = entry
    return cards if isinstance(cards, list) else []


async def _load_items(session: Any, project: Any) -> dict[str, dict[str, str]]:
    rows = list(
        (
            await session.execute(
                select(Entity).where(
                    Entity.project_id == project.id, Entity.type.in_(["prop", "item"])
                )
            )
        ).scalars()
    )
    out: dict[str, dict[str, str]] = {}
    for entity in rows:
        if entity_is_archived(entity):
            continue
        code = str(entity.code or "").strip()
        if not code:
            continue
        attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
        out[code] = {
            "name": _text(entity.name or attrs.get("название")),
            "description": _text(attrs.get("описание") or attrs.get("description")),
        }
    return out


def _walk_texts(value: Any) -> list[str]:
    """All strings from a nested scene-state object (for code references)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        rows: list[str] = []
        for key, item in value.items():
            rows.extend(_walk_texts(key))
            rows.extend(_walk_texts(item))
        return rows
    if isinstance(value, (list, tuple)):
        rows = []
        for item in value:  # type: ignore[assignment]
            rows.extend(_walk_texts(item))
        return rows
    return []


def _character_identity(code: str, chars: Mapping[str, Mapping[str, Any]]) -> str:
    current = code
    seen: set[str] = set()
    while current not in seen and current in chars:
        seen.add(current)
        rules = _text(chars.get(current, {}).get("правила"))
        if not rules or not _CHARACTER.fullmatch(rules) or rules == current:
            break
        current = rules
    return current


def _base_of_variant(
    code: str, chars: Mapping[str, Mapping[str, Any]], names: Mapping[str, str]
) -> str:
    rules = _text(chars.get(code, {}).get("правила"))
    if rules and _CHARACTER.fullmatch(rules):
        return rules
    match = _VARIATION.search(names.get(code, ""))
    return match.group(1) if match else ""


async def _next_item_code(session: Any, project: Any) -> str:
    existing = [
        str(row or "").strip()
        for row in (
            await session.execute(
                select(Entity.code).where(
                    Entity.project_id == project.id, Entity.type == "prop"
                )
            )
        ).scalars()
        if str(row or "").strip()
    ]
    return f"p{len(existing) + 1:02d}"


def _problem(
    *,
    code: str,
    category: str,
    owner: str,
    scenes: list[int],
    what: str,
    evidence: str,
    should: str,
    rebuild: list[str],
    importance: str = "средняя",
) -> dict[str, Any]:
    return {
        "код": code,
        "категория": category,
        "важность": importance,
        "сцены": sorted({int(n) for n in scenes}),
        "звенья": [],
        "шоты": [],
        "что_не_так": what,
        "доказательство": evidence,
        "что_должно_быть": should,
        "нода_владелец": owner,
        "пересобрать": rebuild,
    }


async def scan(session: Any, project: Any) -> dict[str, Any]:
    """Read-only audit. Returns problems, raw counters and repair proposals."""
    chars = await apply.load_characters(session, project)
    items = await _load_items(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    plan = _load_plan(project)
    raw_plan_locs = plan.get("locations")
    plan_locs: Mapping[str, Any] = raw_plan_locs if isinstance(raw_plan_locs, Mapping) else {}
    raw_bindings = plan.get("scenes")
    bindings: Mapping[str, Any] = raw_bindings if isinstance(raw_bindings, Mapping) else {}
    space = _space_scenes(project)
    frames = sorted(
        await apply.load_scenes(session, project),
        key=lambda frame: int(getattr(frame, "number", 0) or 0),
    )

    char_names: dict[str, str] = {
        code: _text(card.get("имя")) for code, card in chars.items()
    }
    char_name_codes: dict[str, set[str]] = defaultdict(set)
    for code, name in char_names.items():
        if name:
            char_name_codes[_norm(name)].add(code)
    item_names: dict[str, str] = {code: card["name"] for code, card in items.items()}
    item_name_codes: dict[str, set[str]] = defaultdict(set)
    for code, name in item_names.items():
        if name:
            item_name_codes[_norm(name)].add(code)

    char_refs: dict[str, set[int]] = defaultdict(set)
    char_layer_refs: dict[str, set[int]] = defaultdict(set)
    char_display: dict[str, str] = {}
    unknown_chars: dict[str, set[int]] = defaultdict(set)
    scene_cast_tokens: dict[int, list[Any]] = {}
    scene_cast_codes: dict[int, set[str]] = defaultdict(set)
    scene_layer_chars: dict[int, set[str]] = defaultdict(set)

    item_code_refs: dict[str, set[int]] = defaultdict(set)
    item_id_refs: dict[str, set[int]] = defaultdict(set)
    item_display: dict[str, str] = {}
    item_aliases: dict[str, set[str]] = defaultdict(set)
    item_shot_refs: dict[str, set[str]] = defaultdict(set)
    item_context: dict[str, list[str]] = defaultdict(list)
    scene_layer_item_ids: dict[int, set[str]] = defaultdict(set)
    unknown_item_codes: dict[str, set[int]] = defaultdict(set)
    unknown_item_names: dict[str, dict[str, Any]] = {}

    loc_refs: dict[str, set[int]] = defaultdict(set)
    scene_loc_refs: dict[int, set[str]] = defaultdict(set)
    loc_description: dict[str, str] = defaultdict(str)
    unknown_locs: dict[str, set[int]] = defaultdict(set)

    dialogue_gaps: list[dict[str, Any]] = []
    shot_dialogue_issues: list[dict[str, Any]] = []
    cast_deltas: dict[int, dict[str, list[str]]] = {}
    item_deltas: dict[int, dict[str, list[str]]] = {}

    def register_char(
        code: str, scene: int, source: str, *, layer: bool, display: str = ""
    ) -> None:
        code = code.strip()
        if not code:
            return
        char_refs[code].add(scene)
        if layer:
            char_layer_refs[code].add(scene)
            scene_layer_chars[scene].add(code)
        if display and not char_display.get(code):
            char_display[code] = display
        if code not in chars:
            unknown_chars[code].add(scene)
        if not char_display.get(code) and code in char_names and char_names[code]:
            char_display[code] = char_names[code]

    def register_char_token(
        token: Any, scene: int, source: str, *, layer: bool, display: str = ""
    ) -> None:
        if isinstance(token, Mapping):
            code = _text(token.get("код") or token.get("code") or token.get("id"))
            name = _text(token.get("имя") or display)
            if _CHARACTER.fullmatch(code):
                register_char(code, scene, source, layer=layer, display=name)
            elif name and _norm(name) in char_name_codes:
                for code2 in char_name_codes[_norm(name)]:
                    register_char(code2, scene, source, layer=layer)
            return
        if not isinstance(token, str):
            return
        raw = token.strip()
        if not raw:
            return
        if _CHARACTER.fullmatch(raw) or raw in chars:
            register_char(raw, scene, source, layer=layer, display=display)
            return
        for code2 in sorted(char_name_codes.get(_norm(raw), ())):
            register_char(code2, scene, source, layer=layer)

    def register_item_identity(identity: str, scene: int, *, shot_id: str = "") -> None:
        if not identity:
            return
        item_id_refs[identity].add(scene)
        scene_layer_item_ids[scene].add(identity)
        if shot_id:
            item_shot_refs[identity].add(shot_id)

    def resolve_item_tokens(value: Any) -> set[str]:
        """Canonical item identities from one value (dict/string)."""
        out: set[str] = set()
        if isinstance(value, Mapping):
            code = _text(value.get("код") or value.get("code") or value.get("id"))
            name = _text(
                value.get("название") or value.get("name") or value.get("предмет")
            )
            if _ITEM.fullmatch(code):
                out.add(code)
                if name:
                    item_aliases[code].add(_norm(name))
            if name:
                known = item_name_codes.get(_norm(name))
                if known:
                    out.update(sorted(known))
                elif not _ITEM.fullmatch(code):
                    out.add(f"name:{_norm(name)}")
        elif isinstance(value, str):
            raw = value.strip()
            if not raw:
                return out
            if _ITEM.fullmatch(raw):
                out.add(raw)
            elif _norm(raw) in item_name_codes:
                out.update(sorted(item_name_codes[_norm(raw)]))
            else:
                out.add(f"name:{_norm(raw)}")
        return out

    def item_label(identity: str) -> str:
        if identity.startswith("name:"):
            return (
                unknown_item_names.get(identity, {}).get("name")
                or item_display.get(identity)
                or identity[5:]
            )
        return (
            item_names.get(identity)
            or item_display.get(identity)
            or (f"Предмет {identity}" if identity.startswith("p") else identity)
        )

    def register_item(value: Any, scene: int, source: str, *, shot_id: str = "") -> None:
        display_name = ""
        if isinstance(value, Mapping):
            display_name = _text(
                value.get("название") or value.get("name") or value.get("предмет")
            )
        elif isinstance(value, str) and not _ITEM.fullmatch(value.strip()):
            display_name = _text(value)
        identities = resolve_item_tokens(value)
        for identity in identities:
            register_item_identity(identity, scene, shot_id=shot_id)
            if identity.startswith("code:"):
                continue
            if identity.startswith("name:"):
                name = identity[5:]
                bucket = unknown_item_names.setdefault(
                    identity,
                    {"name": display_name or name, "scenes": set(), "context": []},
                )
                bucket["scenes"].add(scene)
            elif _ITEM.fullmatch(identity):
                item_code_refs[identity].add(scene)
                name = ""
                fragments: list[str] = []
                if isinstance(value, Mapping):
                    name = _text(
                        value.get("название")
                        or value.get("name")
                        or value.get("предмет")
                    )
                    for field in ("где", "состояние", "у_кого"):
                        text = _text(value.get(field))
                        if text:
                            fragments.append(text)
                elif isinstance(value, str):
                    name = ""
                if name:
                    item_display.setdefault(identity, name)
                if fragments:
                    item_context[identity].extend(fragments)
                if identity not in items:
                    unknown_item_codes[identity].add(scene)
                else:
                    item_names[identity] = item_names.get(identity) or name

    def register_location(token: Any, scene: int, source: str) -> None:
        raw = _text(token)
        if not raw:
            return
        if raw in backgrounds and raw not in plan_locs:
            return
        loc_refs[raw].add(scene)
        scene_loc_refs[scene].add(raw)
        if raw not in plan_locs:
            unknown_locs[raw].add(scene)

    for frame in frames:
        number = int(getattr(frame, "number", 0) or 0)
        attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
        scene_cast_tokens[number] = list(attrs.get("персонажи") or [])
        for token in scene_cast_tokens[number]:
            register_char_token(token, number, "состав сцены", layer=False)

        logic = attrs.get("логика_сцены")
        records = shot_inputs.scene_records(logic)
        speech = attrs.get("речь") if isinstance(attrs.get("речь"), Mapping) else {}
        speech_lines = speech.get("реплики") if isinstance(speech, Mapping) else []
        if not isinstance(speech_lines, list):
            speech_lines = []
        words_texts: list[str] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            root = _text(record.get("код_локации"))
            if root:
                register_location(root, number, "логика: код_локации")
            units = record.get("единицы")
            for unit in units if isinstance(units, list) else []:
                if not isinstance(unit, Mapping):
                    continue
                who_code = _text(unit.get("кто_код"))
                if _CHARACTER.fullmatch(who_code):
                    register_char(
                        who_code,
                        number,
                        "логика",
                        layer=True,
                        display=_text(unit.get("кто"))
                        if not _CHARACTER.fullmatch(_text(unit.get("кто")))
                        else "",
                    )
                elif _ITEM.fullmatch(who_code):
                    register_item({"код": who_code}, number, "логика: кто_код")
                base = _text(unit.get("кто"))
                register_char_token(base, number, "логика: кто", layer=True)
                who = _text(unit.get("кто"))
                if _CHARACTER.fullmatch(who):
                    register_char(who, number, "логика: кто", layer=True)
                words = unit.get("слова")
                if isinstance(words, Mapping):
                    word_text = _text(words.get("текст"))
                    if word_text:
                        words_texts.append(word_text)
                    word_code = _text(words.get("код"))
                    register_char_token(word_code, number, "логика: слова", layer=True)
                    register_char_token(
                        words.get("кто"), number, "логика: слова", layer=True
                    )
                for raw_item in unit.get("предметы") or []:
                    register_item(raw_item, number, "логика")
                unit_bg = _text(unit.get("фон_код"))
                if unit_bg:
                    register_location(unit_bg, number, "логика: фон_код")

        for field in ("начальное_состояние", "конечное_состояние", "персонажи_из_сцен"):
            for text in _walk_texts(attrs.get(field)):
                for code in _CHARACTERS_IN_TEXT.findall(text):
                    register_char_token(code, number, field, layer=True)
                for code in _ITEMS_IN_TEXT.findall(text):
                    register_item(code, number, field)

        for raw_card in _cards(attrs, number, space):
            if not isinstance(raw_card, Mapping):
                continue
            card_bg = _text(raw_card.get("фон_код"))
            if card_bg:
                register_location(card_bg, number, "пространство: фон_код")
            for side in ("до", "после"):
                section = raw_card.get(side)
                if not isinstance(section, Mapping):
                    continue
                for person in section.get("персонажи") or []:
                    if isinstance(person, Mapping):
                        register_char_token(
                            person,
                            number,
                            "пространство",
                            layer=True,
                            display=_text(person.get("имя")),
                        )
                for raw_item in section.get("предметы") or []:
                    register_item(raw_item, number, "пространство")

        raw_shots = attrs.get("кадры")
        shots: list[Any] = raw_shots if isinstance(raw_shots, list) else []
        for shot in shots:
            if not isinstance(shot, Mapping):
                continue
            shot_id = _text(shot.get("id"))
            blob = f"{shot.get('кто_где') or ''} {shot.get('позы') or ''}"
            for code in set(_CHARACTERS_IN_TEXT.findall(blob)):
                register_char(code, number, "шоты", layer=True)
                found = re.search(
                    rf"([^,.;:()]{{1,60}})\\({re.escape(code)}\\)", blob
                )
                if found:
                    register_char(
                        code,
                        number,
                        "шоты",
                        layer=True,
                        display=_text(found.group(1)),
                    )
            camera = shot.get("съемка")
            endpoints = []
            if isinstance(camera, Mapping):
                endpoints = [
                    camera.get(side)
                    for side in ("начало", "конец")
                    if isinstance(camera.get(side), Mapping)
                ]
            for endpoint in endpoints:
                for visible in endpoint.get("видимые") or []:  # type: ignore[union-attr]
                    if not isinstance(visible, Mapping):
                        continue
                    code = _text(visible.get("код"))
                    if _CHARACTER.fullmatch(code):
                        register_char(code, number, "шоты: видимые", layer=True)
                    elif _ITEM.fullmatch(code):
                        register_item(code, number, "шоты: видимые", shot_id=shot_id)
            space_block = shot.get("пространство")
            if isinstance(space_block, Mapping):
                initial = space_block.get("initial")
                if isinstance(initial, Mapping):
                    for code, state in initial.items():
                        code_text = _text(code)
                        if _CHARACTER.fullmatch(code_text):
                            register_char(
                                code_text, number, "шоты: initial", layer=True
                            )
                            if isinstance(state, Mapping):
                                for appearance in _walk_texts(
                                    state.get("appearance")
                                ):
                                    for variant in _CHARACTERS_IN_TEXT.findall(
                                        appearance
                                    ):
                                        register_char(
                                            variant,
                                            number,
                                            "шоты: appearance",
                                            layer=True,
                                        )
                        elif _ITEM.fullmatch(code_text):
                            register_item(
                                code_text, number, "шоты: initial", shot_id=shot_id
                            )
                changes = space_block.get("changes")
                if isinstance(changes, list):
                    for change in changes:
                        if not isinstance(change, Mapping):
                            continue
                        entity_code = _text(change.get("entity"))
                        if _CHARACTER.fullmatch(entity_code):
                            register_char(
                                entity_code, number, "шоты: changes", layer=True
                            )
                            if _text(change.get("field")) == "appearance":
                                for text in _walk_texts(
                                    change.get("to") or change.get("after")
                                ):
                                    for variant in _CHARACTERS_IN_TEXT.findall(text):
                                        register_char(
                                            variant,
                                            number,
                                            "шоты: changes",
                                            layer=True,
                                        )
                        elif _ITEM.fullmatch(entity_code):
                            register_item(
                                entity_code,
                                number,
                                "шоты: changes",
                                shot_id=shot_id,
                            )
            for raw_item in shot.get("предметы") or []:
                register_item(raw_item, number, "шоты", shot_id=shot_id)
            shot_bg = _text(shot.get("фон_код"))
            if shot_bg:
                register_location(shot_bg, number, "шоты: фон_код")
            for rep in shot.get("реплики") or []:
                if not isinstance(rep, Mapping):
                    continue
                register_char_token(
                    rep.get("кто"), number, "шоты: реплики", layer=True
                )
        for raw_rep in speech_lines:
            if not isinstance(raw_rep, Mapping):
                continue
            register_char_token(raw_rep.get("кто"), number, "речь", layer=True)

        speech_norm = [_norm(row.get("текст")) for row in speech_lines if isinstance(row, Mapping)]
        missing_lines = [
            index + 1
            for index, text in enumerate(speech_norm)
            if text and text not in {_norm(word) for word in words_texts}
        ]
        if missing_lines:
            dialogue_gaps.append(
                {
                    "scene": number,
                    "lines": missing_lines,
                    "texts": [
                        _text(speech_lines[index - 1].get("текст"))
                        for index in missing_lines
                    ],
                }
            )
        if shots:
            ids: list[int] = []
            for shot in shots:
                if not isinstance(shot, Mapping):
                    continue
                for raw_id in shot.get("реплики_ids") or []:
                    if isinstance(raw_id, int) and not isinstance(raw_id, bool):
                        ids.append(raw_id)
            expected = list(range(1, len(speech_lines) + 1))
            need_check = bool(speech_lines) or bool(ids)
            if need_check and ids != expected:
                shot_dialogue_issues.append(
                    {"scene": number, "expected": expected, "actual": ids}
                )

        cast_codes = {
            _text(token)
            for token in scene_cast_tokens[number]
            if isinstance(token, str)
            and (_CHARACTER.fullmatch(_text(token)) or _text(token) in chars)
        }
        scene_cast_codes[number] = cast_codes
        cast_identities = {
            _character_identity(code, chars) for code in cast_codes
        }
        layer_identities = {
            _character_identity(code, chars)
            for code in scene_layer_chars.get(number, set())
        }
        if scene_layer_chars.get(number):
            extra_identities = cast_identities - layer_identities
            if extra_identities:
                remove = sorted(
                    code
                    for code in cast_codes
                    if _character_identity(code, chars) in extra_identities
                )
                if remove:
                    cast_deltas.setdefault(number, {}).setdefault("remove", []).extend(
                        remove
                    )
            missing_identities = layer_identities - cast_identities
            for identity in sorted(missing_identities):
                candidates = sorted(
                    code
                    for code in scene_layer_chars[number]
                    if _character_identity(code, chars) == identity
                )
                if not candidates and identity in chars:
                    candidates = [identity]
                add = [code for code in candidates if code not in cast_codes]
                if add:
                    cast_deltas.setdefault(number, {}).setdefault("add", []).extend(add)

    # global use / unused characters (base of used variant is used too)
    used_chars: set[str] = set(char_refs)
    for code in list(char_refs):
        base = _character_identity(code, chars)
        used_chars.add(base)
        rules = _text(chars.get(code, {}).get("правила"))
        if rules:
            used_chars.add(rules)
    unused_chars = sorted(set(chars) - used_chars)

    # Before pairing scene lists, separate three cases among "unknown" item
    # identities:
    #   1) a wrong code repeats an existing card by name (p37 -> p02);
    #   2) a missing card has a gap before its code (p38/p39 with free p37);
    #   3) a genuinely new item.
    original_unknown_items = {
        code: set(scenes) for code, scenes in unknown_item_codes.items()
    }
    item_code_remap: dict[str, str] = {}
    item_alias_conflicts: dict[str, set[str]] = {}
    item_renumbered: dict[str, str] = {}
    item_conflict_scenes: dict[str, set[int]] = {}

    for ucode in sorted(unknown_item_codes, key=_numeric):
        if ucode in items:
            continue
        names = set(item_aliases.get(ucode, set()))
        if item_display.get(ucode):
            names.add(_norm(item_display[ucode]))
        targets: set[str] = set()
        for name in names:
            targets.update(item_name_codes.get(name, set()))
        targets.discard(ucode)
        if len(targets) != 1:
            continue
        target = next(iter(targets))
        item_code_remap[ucode] = target
        item_alias_conflicts[ucode] = set(targets)
        item_conflict_scenes[ucode] = set(item_id_refs.get(ucode, set()))
        if ucode in item_id_refs:
            item_id_refs.setdefault(target, set()).update(item_id_refs.pop(ucode))
        for item_ids in scene_layer_item_ids.values():
            if ucode in item_ids:
                item_ids.discard(ucode)
                item_ids.add(target)
        unknown_item_codes.pop(ucode, None)
        item_aliases.pop(ucode, None)

    existing_prop_codes = {
        _text(row)
        for row in (
            await session.execute(
                select(Entity.code).where(
                    Entity.project_id == project.id, Entity.type == "prop"
                )
            )
        ).scalars()
    }
    next_number = _numeric(await _next_item_code(session, project))
    for ucode in sorted(list(unknown_item_codes), key=_numeric):
        if ucode in items:
            continue
        number = _numeric(ucode)
        if number == next_number:
            next_number += 1
            continue
        if number > next_number:
            new_code = f"p{next_number:02d}"
            if new_code in existing_prop_codes or new_code in items:
                continue
            item_code_remap[ucode] = new_code
            item_renumbered[ucode] = new_code
            item_conflict_scenes[ucode] = set(
                unknown_item_codes.get(ucode, set())
            ) | set(item_id_refs.get(ucode, set()))
            if ucode in item_id_refs:
                item_id_refs.setdefault(new_code, set()).update(
                    item_id_refs.pop(ucode)
                )
            for item_ids in scene_layer_item_ids.values():
                if ucode in item_ids:
                    item_ids.discard(ucode)
                    item_ids.add(new_code)
            if ucode in item_display:
                item_display.setdefault(new_code, item_display[ucode])
            if ucode in item_context:
                item_context[new_code].extend(item_context.pop(ucode))
            if ucode in item_shot_refs:
                item_shot_refs[new_code].update(item_shot_refs.pop(ucode))
            unknown_item_codes[new_code] = unknown_item_codes.pop(ucode)
            if ucode in item_aliases:
                item_aliases[new_code] = item_aliases.pop(ucode)
            next_number += 1

    # Unknown item codes often have a readable name in the data.  Alias that
    # name to its code before matching scene item lists, and fold name-only
    # identities into the code they uniquely refer to.
    for code, aliases in item_aliases.items():
        for alias in aliases:
            item_name_codes[alias].add(code)
    for ucode in unknown_item_codes:
        uname = item_display.get(ucode)
        if uname:
            item_name_codes[_norm(uname)].add(ucode)
    remap: dict[str, str] = {}
    for norm_name, codes in item_name_codes.items():
        if len(codes) == 1:
            remap[f"name:{norm_name}"] = next(iter(codes))
    if remap:
        for old, new in remap.items():
            if old in item_id_refs:
                item_id_refs[new].update(item_id_refs.pop(old))
        for renamed_ids in scene_layer_item_ids.values():
            for old, new in remap.items():
                if old in renamed_ids:
                    renamed_ids.discard(old)
                    renamed_ids.add(new)
        for old in list(unknown_item_names):
            if old in remap:
                unknown_item_names.pop(old)

    # items per scene sync
    for frame in frames:
        number = int(getattr(frame, "number", 0) or 0)
        attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
        tokens = [x for x in (attrs.get("предметы") or []) if isinstance(x, str)]
        raw_identities: dict[str, set[str]] = {}
        for token in tokens:
            raw_identities[token] = resolve_item_tokens(token)
        scene_ids: set[str] = set()
        for token_ids in raw_identities.values():
            scene_ids.update(token_ids)
        layer_ids = scene_layer_item_ids.get(number, set())
        if not layer_ids and not scene_ids:
            continue
        extra_ids = scene_ids - layer_ids
        extra_tokens = [
            token for token, ids in raw_identities.items() if ids and ids <= extra_ids
        ]
        if extra_tokens:
            item_deltas.setdefault(number, {}).setdefault("remove", []).extend(
                extra_tokens
            )
        missing = layer_ids - scene_ids
        if missing:
            add_names: list[str] = []
            for identity in sorted(missing):
                label = item_label(identity)
                if label and label not in add_names:
                    add_names.append(label)
            if add_names:
                item_deltas.setdefault(number, {}).setdefault("add", []).extend(
                    add_names
                )

    # unknown / unused items
    item_used_ids = set(item_id_refs)
    # Item identities are bare codes; unknown names use a "name:" prefix.
    unused_item_codes = sorted(code for code in items if code not in item_used_ids)
    unknown_item_codes_final = {
        code: scenes for code, scenes in unknown_item_codes.items() if code not in items
    }
    unknown_names_final = {
        identity: bucket
        for identity, bucket in unknown_item_names.items()
        if identity not in {f"code:{code}" for code in items}
    }

    # locations
    for scene_number, binding in bindings.items():
        if isinstance(binding, Mapping):
            register_location(binding.get("location_id"), int(scene_number), "привязка")
    for _code, card in backgrounds.items():
        attrs = card if isinstance(card, Mapping) else {}
        for field in ("location_id", "location_reference_code"):
            value = _text(attrs.get(field))
            if value in plan_locs:
                loc_refs[value].add(0)
    used_locs = set(loc_refs)
    unknown_locs_final = {
        loc: scenes for loc, scenes in unknown_locs.items() if loc not in plan_locs
    }
    unused_locs = sorted(set(plan_locs) - used_locs)

    # items to add: contiguous unknown codes first, then unknown names
    next_item = await _next_item_code(session, project)
    items_to_add: list[dict[str, Any]] = []
    blocked_items: list[str] = []
    expected_num = _numeric(next_item)
    for code in sorted(unknown_item_codes_final, key=_numeric):
        if _numeric(code) != expected_num:
            blocked_items.append(code)
            continue
        name = item_display.get(code) or item_names.get(code) or f"Предмет {code}"
        context = item_context.get(code) or []
        description = _item_description(name, context)
        items_to_add.append(
            {
                "code": code,
                "name": name,
                "description": description,
                "frames": sorted(item_shot_refs.get(code, set())),
            }
        )
        expected_num += 1
    for identity, bucket in sorted(unknown_names_final.items()):
        name = _text(bucket.get("name")) or identity[5:]
        if not name:
            continue
        code = f"p{expected_num:02d}"
        description = _item_description(name, [])
        items_to_add.append(
            {"code": code, "name": name, "description": description, "frames": []}
        )
        expected_num += 1

    # unused item tail (safe archival without renumbering)
    sorted_items = sorted(items, key=_numeric)
    tail_unused: list[str] = []
    for code in reversed(sorted_items):
        if code in unused_item_codes:
            tail_unused.append(code)
        else:
            break
    tail_unused.reverse()
    blocked_unused = [code for code in unused_item_codes if code not in tail_unused]

    # locations to add/remove and bindings
    locations_to_add: dict[str, str] = {}
    for loc, scenes in unknown_locs_final.items():
        desc = loc_description.get(loc) or ""
        if not desc:
            for frame in frames:
                if int(getattr(frame, "number", 0) or 0) not in scenes:
                    continue
                attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
                desc = _text(attrs.get("место"))
                if desc:
                    break
        locations_to_add[loc] = desc or f"Локация «{loc}»."
    bindings_to_add: dict[str, str] = {}
    for frame in frames:
        scene_key = str(int(getattr(frame, "number", 0) or 0))
        if scene_key in bindings:
            continue
        location_id = ""
        attrs = frame.attrs if isinstance(frame.attrs, Mapping) else {}
        logic = attrs.get("логика_сцены")
        for record in shot_inputs.scene_records(logic):
            location_id = _text(record.get("код_локации"))
            if location_id:
                break
        if location_id:
            bindings_to_add[scene_key] = location_id

    problems: list[dict[str, Any]] = []
    # unknown characters
    for code, scenes in sorted(unknown_chars.items()):
        problems.append(
            _problem(
                code=f"INT_Персонажи_отсутствующий_персонаж_{code}",
                category="отсутствующий_персонаж",
                owner="Персонажи",
                scenes=sorted(scenes),
                what=f"Код {code} используется в данных, но персонажа с таким кодом нет в реестре.",
                evidence=f"Сцены: {sorted(scenes)}; ссылки в реестре отсутствуют.",
                should="Добавить карточку персонажа и включить его в нужные сцены/слои.",
                rebuild=["Персонажи", "Сцены", "Логика", "Пространство", "Шоты"],
            )
        )
    # unused characters
    for code in unused_chars:
        problems.append(
            _problem(
                code=f"INT_Персонажи_лишний_персонаж_{code}",
                category="лишний_персонаж",
                owner="Персонажи",
                scenes=[],
                what=f"Персонаж {code} не упоминается ни в одной сцене, логике, пространстве, шотах, речи или составе сцен.",
                evidence=f"Активная запись реестра: {char_names.get(code) or code}.",
                should="Убрать из активного реестра (в архив), если он не нужен.",
                rebuild=["Персонажи"],
            )
        )
    for code, scenes in sorted(original_unknown_items.items()):
        if code in item_alias_conflicts:
            continue
        renumbered = item_renumbered.get(code)
        tail = (
            f" После выравнивания свободных кодов карточка будет добавлена как {renumbered}."
            if renumbered
            else ""
        )
        problems.append(
            _problem(
                code=f"INT_Предметы_пропущенный_предмет_{code}",
                category="пропущенный_предмет",
                owner="Предметы",
                scenes=sorted(scenes),
                what=(
                    f"Код {code} используется в данных, но предмета с таким кодом нет в реестре."
                    + tail
                ),
                evidence=(
                    f"Сцены: {sorted(scenes)}; имя из данных: "
                    f"{item_display.get(code) or '—'}; новый код: {renumbered or code}."
                ),
                should=(
                    "Добавить карточку предмета и включить его в нужные сцены/слои."
                    + (f" Использовать свободный код {renumbered}." if renumbered else "")
                ),
                rebuild=["Предметы", "Сцены", "Логика", "Пространство", "Шоты"],
            )
        )
    for code, targets in sorted(item_alias_conflicts.items()):
        target = next(iter(targets))
        conflict_scenes = sorted(item_conflict_scenes.get(code, set()))
        problems.append(
            _problem(
                code=f"INT_Предметы_конфликт_кода_{code}",
                category="другое",
                owner="Предметы",
                scenes=conflict_scenes,
                what=(
                    f"Код {code} используется для предмета «{item_display.get(code) or code}», "
                    f"но такой предмет уже есть под кодом {target}."
                ),
                evidence=(
                    f"Совпадение по имени с активной карточкой {target}; "
                    f"ссылки на {code} надо перевести на {target}."
                ),
                should=(
                    f"Заменить {code} на {target} во всех слоях; не создавать новую карточку."
                ),
                rebuild=["Предметы", "Сцены", "Логика", "Пространство", "Шоты"],
                importance="высокая",
            )
        )
    for identity, bucket in sorted(unknown_names_final.items()):
        name_scenes = sorted(bucket.get("scenes") or set())
        problems.append(
            _problem(
                code=f"INT_Предметы_пропущенный_предмет_имя_{_hash(identity)}",
                category="пропущенный_предмет",
                owner="Предметы",
                scenes=name_scenes,
                what=f"Предмет «{bucket.get('name')}» используется в данных, но не заведён в реестре.",
                evidence=f"Сцены: {name_scenes}; код в данных не указан.",
                should="Добавить карточку предмета и включить его в нужные сцены/слои.",
                rebuild=["Предметы", "Сцены", "Логика", "Пространство", "Шоты"],
            )
        )
    for code in unused_item_codes:
        problems.append(
            _problem(
                code=f"INT_Предметы_лишний_предмет_{code}",
                category="лишний_предмет",
                owner="Предметы",
                scenes=[],
                what=f"Предмет {code} не используется ни в одной сцене, логике, пространстве или шотах.",
                evidence=f"Активная запись реестра: {item_names.get(code) or code}.",
                should="Убрать из активного реестра (в архив).",
                rebuild=["Предметы"],
            )
        )
    for loc, scenes in sorted(unknown_locs_final.items()):
        problems.append(
            _problem(
                code=f"INT_Локации_отсутствующая_локация_{_slug(loc)}",
                category="отсутствующая_локация",
                owner="Локации",
                scenes=sorted(scenes),
                what=f"Локация {loc} используется, но её нет в пространственном плане.",
                evidence=f"Сцены: {sorted(scenes)}.",
                should="Добавить паспорт локации и привязки сцен.",
                rebuild=["Локации", "Пространство", "Шоты"],
            )
        )
    for loc in unused_locs:
        problems.append(
            _problem(
                code=f"INT_Локации_лишняя_локация_{_slug(loc)}",
                category="лишняя_локация",
                owner="Локации",
                scenes=[],
                what=f"Локация {loc} есть в пространственном плане, но не используется ни одной сценой/фоном.",
                evidence=f"Ключ plan.locations: {loc}.",
                should="Убрать неиспользуемую локацию из пространственного плана.",
                rebuild=["Локации"],
            )
        )
    for delta_scene, delta in sorted(cast_deltas.items()):
        if delta.get("remove"):
            problems.append(
                _problem(
                    code=f"INT_Персонажи_лишний_в_сцене_{delta_scene}",
                    category="лишний_персонаж_в_сцене",
                    owner="Сцены",
                    scenes=[delta_scene],
                    what="В составе сцены есть персонажи, которые не задействованы в её логике, пространстве, шотах и речи.",
                    evidence=f"Сцена {delta_scene}: {', '.join(delta['remove'])}.",
                    should="Убрать лишних из состава сцены или добавить действие с ними.",
                    rebuild=["Сцены"],
                )
            )
        if delta.get("add"):
            problems.append(
                _problem(
                    code=f"INT_Персонажи_пропущен_в_сцене_{delta_scene}",
                    category="невидимый_участник",
                    owner="Сцены",
                    scenes=[delta_scene],
                    what="Персонаж задействован в слоях сцены, но отсутствует в её составе.",
                    evidence=f"Сцена {delta_scene}: {', '.join(delta['add'])}.",
                    should="Добавить участника в состав сцены.",
                    rebuild=["Сцены"],
                )
            )
    for delta_scene, delta in sorted(item_deltas.items()):
        if delta.get("remove"):
            problems.append(
                _problem(
                    code=f"INT_Предметы_лишний_в_сцене_{delta_scene}",
                    category="лишний_предмет_в_сцене",
                    owner="Сцены",
                    scenes=[delta_scene],
                    what="В составе сцены есть предметы, которые не используются в её логике, пространстве и шотах.",
                    evidence=f"Сцена {delta_scene}: {', '.join(delta['remove'])}.",
                    should="Убрать лишние из состава сцены или добавить действие/предмет в слои.",
                    rebuild=["Сцены"],
                )
            )
        if delta.get("add"):
            problems.append(
                _problem(
                    code=f"INT_Предметы_пропущен_в_сцене_{delta_scene}",
                    category="пропущенный_предмет",
                    owner="Сцены",
                    scenes=[delta_scene],
                    what="Предмет используется в слоях сцены, но отсутствует в её составе.",
                    evidence=f"Сцена {delta_scene}: {', '.join(delta['add'])}.",
                    should="Добавить предмет в состав сцены.",
                    rebuild=["Сцены"],
                )
            )
    for gap in dialogue_gaps:
        problems.append(
            _problem(
                code=f"INT_Логика_не_адресована_реплика_{gap['scene']}",
                category="разрыв_логики",
                owner="Логика",
                scenes=[gap["scene"]],
                what="Реплики сцены не представлены в единицах логики полярно.",
                evidence=f"Сцена {gap['scene']}: не найдено в звеньях: {sorted(set(gap['texts']))}.",
                should="Добавить в Логику звено с репликой (порядок и до/после), затем пересобрать Пространство и Шоты.",
                rebuild=["Логика", "Пространство", "Шоты"],
                importance="высокая",
            )
        )
    for issue in shot_dialogue_issues:
        problems.append(
            _problem(
                code=f"INT_Шоты_реплики_расходятся_{issue['scene']}",
                category="разрыв_логики",
                owner="Шоты",
                scenes=[issue["scene"]],
                what="Реплики в шотах не совпадают с речью сцены.",
                evidence=f"Сцена {issue['scene']}: реплики_ids={issue['actual']}, ожидалось {issue['expected']}.",
                should="Пересобрать Шоты этой сцены из актуальной речи.",
                rebuild=["Шоты"],
                importance="высокая",
            )
        )

    fix = {
        "characters_to_add": {
            code: {
                "имя": char_display.get(code)
                or char_names.get(code)
                or f"Персонаж {code}",
                "внешность": "",
                "одежда": "",
                "характер": "",
                "правила": _base_of_variant(code, chars, char_display),
                "голос": "",
            }
            for code in sorted(unknown_chars)
        },
        "characters_unused": unused_chars,
        "items_to_add": items_to_add,
        "items_blocked": blocked_items,
        "items_tail_removable": tail_unused,
        "items_unused_blocked": blocked_unused,
        "locations_to_add": locations_to_add,
        "locations_remove": unused_locs,
        "bindings_to_add": bindings_to_add,
        "cast_deltas": cast_deltas,
        "item_deltas": item_deltas,
        "item_code_remap": item_code_remap,
        "item_alias_conflicts": item_alias_conflicts,
        "item_renumbered": item_renumbered,
    }
    fixable = bool(
        fix["characters_to_add"]
        or fix["characters_unused"]
        or fix["items_to_add"]
        or fix["items_tail_removable"]
        or fix["locations_to_add"]
        or fix["locations_remove"]
        or fix["bindings_to_add"]
        or cast_deltas
        or item_deltas
        or item_code_remap
    )
    return {
        "problems": problems,
        "fix": fix,
        "fixable": fixable,
        "counts": {
            "сцен": len(frames),
            "персонажей_в_реестре": len(chars),
            "предметов_в_реестре": len(items),
            "локаций_в_плане": len(plan_locs),
            "лишних_персонажей": len(unused_chars),
            "неизвестных_персонажей": len(unknown_chars),
            "лишних_предметов": len(unused_item_codes),
            "неизвестных_предметов": (
                len([code for code in original_unknown_items if code not in item_alias_conflicts])
                + len(unknown_names_final)
            ),
            "конфликтов_кодов_предметов": len(item_alias_conflicts),
            "перенумеровано_предметов": len(item_renumbered),
            "неизвестных_локаций": len(unknown_locs_final),
            "лишних_локаций": len(unused_locs),
            "пропущенных_реплик": len(dialogue_gaps),
            "расхождений_реплик_шотов": len(shot_dialogue_issues),
        },
    }


def _item_description(name: str, context: list[str]) -> str:
    pieces: list[str] = []
    for fragment in context:
        cleaned = _text(fragment)
        if cleaned and cleaned not in pieces:
            pieces.append(cleaned)
        if len(pieces) >= 2:
            break
    tail = ". ".join(pieces)
    text = name if not tail else f"{name}. {tail}"
    return text[:500]


async def reconcile(session: Any, project: Any) -> dict[str, Any]:
    """Apply safe per-data-type fixes.  Returns a compact report."""
    from app.services.plan_cinema import patch_repair

    operations = patch_repair.OPERATIONS
    added_chars: list[str] = []
    added_items: list[str] = []
    archived_chars = 0
    archived_items: list[str] = []
    plan_changed = False

    state = await scan(session, project)
    code_remap = dict(state["fix"].get("item_code_remap") or {})
    remapped_frames = 0
    remapped_space = False
    if code_remap:
        remapped_frames, remapped_space = await _apply_item_code_remap(
            session, project, code_remap
        )
        state = await scan(session, project)
    fix = state["fix"]
    for code, card in sorted(fix["characters_to_add"].items()):
        try:
            await operations["character_add"](
                session, project, {"code": code, "character": card}
            )
            added_chars.append(code)
        except Exception:  # noqa: BLE001 - already exists or bad card
            continue
    for row in fix["items_to_add"]:
        try:
            await operations["item_add"](
                session,
                project,
                {
                    "code": row["code"],
                    "name": row["name"],
                    "description": row["description"],
                    "frames": row.get("frames") or [],
                },
            )
            added_items.append(row["code"])
        except Exception:  # noqa: BLE001 - next free code moved or bad card
            continue
    await session.flush()

    frames = {
        int(getattr(frame, "number", 0) or 0): frame
        for frame in await apply.load_scenes(session, project)
    }
    cast_touched = 0
    items_touched = 0
    for number, delta in sorted(fix["cast_deltas"].items()):
        frame = frames.get(number)
        if frame is None:
            continue
        attrs = dict(frame.attrs or {})
        cast = list(attrs.get("персонажи") or [])
        changed = False
        for token in delta.get("remove") or []:
            if token in cast:
                cast.remove(token)
                changed = True
        for code in delta.get("add") or []:
            if code not in cast:
                cast.append(code)
                changed = True
        if changed:
            attrs["персонажи"] = cast
            await apply.write_scene_attrs(
                session, project, str(frame.uuid), {"персонажи": cast}
            )
            cast_touched += 1
    for number, delta in sorted(fix["item_deltas"].items()):
        frame = frames.get(number)
        if frame is None:
            continue
        attrs = dict(frame.attrs or {})
        current = [x for x in (attrs.get("предметы") or []) if isinstance(x, str)]
        changed = False
        for token in delta.get("remove") or []:
            if token in current:
                current.remove(token)
                changed = True
        for name in delta.get("add") or []:
            if name and name not in current:
                current.append(name)
                changed = True
        if changed:
            attrs["предметы"] = current
            await apply.write_scene_attrs(
                session, project, str(frame.uuid), {"предметы": current}
            )
            items_touched += 1
    await session.flush()

    # Re-evaluate after cast sync: characters that only lived in removed casts
    # must now be archived.  Registry archival is marking, never delete.
    state2 = await scan(session, project)
    if state2["fix"]["characters_unused"]:
        keep = {
            code
            for code in (await apply.load_characters(session, project))
            if code not in set(state2["fix"]["characters_unused"])
        }
        archived_chars = await apply.archive_characters_not_in(
            session, project, keep
        )

    # Items: remove only the trailing unused codes, so pNN order stays valid.
    tail = list(state2["fix"]["items_tail_removable"])
    if tail:
        descriptions = list(getattr(project, "item_descriptions", None) or [])
        for code in sorted(tail, key=_numeric, reverse=True):
            entity = (await session.execute(
                select(Entity).where(
                    Entity.project_id == project.id,
                    Entity.type.in_(["prop", "item"]),
                    Entity.code == code,
                )
            )).scalars().first()
            if entity is None:
                continue
            name = _text(entity.name)
            if descriptions:
                last = descriptions[-1]
                if name and name.casefold() not in last.casefold():
                    break
                descriptions.pop()
            attrs = dict(entity.attrs or {})
            attrs["archived"] = True
            attrs["inactive"] = True
            entity.attrs = attrs
            archived_items.append(code)
        project.item_descriptions = descriptions
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(project, "item_descriptions")

    # Spatial plan: add missing simple passports/bindings and remove unused
    # locations.  Only simple description passports are created here.
    state3 = await scan(session, project)
    plan = dict(_load_plan(project)) if _load_plan(project) else {}
    if plan:
        locations = dict(plan.get("locations") or {})
        scenes = dict(plan.get("scenes") or {})
        changed = False
        for loc, description in state3["fix"]["locations_to_add"].items():
            locations[loc] = {
                "id": loc,
                "revision": 1,
                "description": description,
            }
            changed = True
        for loc in state3["fix"]["locations_remove"]:
            if loc in locations:
                locations.pop(loc)
                changed = True
        for number, location_id in state3["fix"]["bindings_to_add"].items():
            if location_id in locations and number not in scenes:
                scenes[number] = {"location_id": location_id, "initial_state": {}}
                changed = True
        if changed:
            plan["locations"] = locations
            plan["scenes"] = scenes
            plan_changed = _write_plan(project, plan)

    final_state = await scan(session, project)
    return {
        "добавлено_персонажей": added_chars,
        "добавлено_предметов": added_items,
        "архивировано_персонажей": archived_chars,
        "архивировано_предметов": archived_items,
        "затронуто_сцен_состав": cast_touched,
        "затронуто_сцен_предметы": items_touched,
        "пространственный_план_изменён": plan_changed,
        "переназначено_кодов_предметов": code_remap,
        "изменено_сцен_переназначением": remapped_frames,
        "space_frames_изменён": remapped_space,
        "осталось_проблем": len(final_state["problems"]),
        "осталось_неисправимых": final_state["fix"],
        "счётчики": final_state["counts"],
    }
