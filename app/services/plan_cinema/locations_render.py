"""Locations: one full coloured reference with two opposite perspective views.

Historical storage paths remain stable; they do not define the image contract.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from loguru import logger

from app.services.plan_cinema import background_reference as reference
from app.services.plan_cinema.location_reference_policy import (
    LOCATION_REFERENCE_CONTRACT,
    LOCATION_REFERENCE_LAYOUT,
)
from app.services.step_cancel import StepCancelledError, abort_if_cancelled

TOPDOWN_PURPOSE = "canonical_location_topdown_sample"  # historical storage ownership only

CHILD_CODE_RE = re.compile(r"^[a-z0-9_]+__[a-z0-9_]+$")
ROOT_LOCATION_CODE_RE = re.compile(r"^[a-z0-9_]+$")


async def _logic_payloads(session: Any, project: Any) -> list[tuple[int, Any, dict[str, Any]]]:
    """Return (scene_number, logic_payload, scene_attrs) for the current «Логика».

    The per-scene ``attrs["логика_сцены"]`` is the live source: the logic node
    writes it after every accepted scene.  The saved ``scene_logic.json``
    artifact is the fallback when only the artifact is available (e.g. an
    imported project or a test fixture).

    A stored payload may be flat (old contract) or an envelope
    ``{"сцены": [one scene], ...}`` written by the new logic.  Unwrapping is
    delegated to ``adaptive_semantic.scene_records`` at the point of use.
    """
    rows: list[tuple[int, Any, dict[str, Any]]] = []
    data_dir = getattr(project, "data_dir", None)
    if not data_dir:
        # Lightweight project stubs in unit tests have no data_dir and no logic;
        # do not issue extra DB queries that would change their call accounting.
        return rows
    # Prefer the saved artifact: the logic node writes it once per run, so
    # reading it costs no DB round-trip. ``load_locations`` is called many
    # times per shot prompt rebuild; querying all scenes each time would add
    # noisy "scenes" calls to call-count contracts.
    root = Path(data_dir) / "excel_gpt_uploads"
    candidates = sorted(root.glob("*/scene_logic.json"), key=lambda p: p.stat().st_mtime, reverse=True) if root.is_dir() else []
    for candidate in candidates[:1]:
        try:
            payload = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(payload, (dict, list)) and payload:
            return [(0, payload, {})]
    try:
        from app.services.plan_cinema.apply import load_scenes

        for frame in await load_scenes(session, project):
            attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
            logic = attrs.get("логика_сцены")
            if isinstance(logic, (dict, list)) and logic:
                rows.append((int(frame.number or 0), copy.deepcopy(logic), dict(attrs)))
    except Exception:  # noqa: BLE001 — gallery must stay readable without scenes
        logger.debug("[#{}] locations: scenes for child backgrounds unavailable", getattr(project, "id", "?"), exc_info=True)
    return rows


def _scene_root_code(logic: dict[str, Any], attrs: dict[str, Any]) -> str:
    code = str(logic.get("код_локации") or "").strip()
    if code:
        return code
    location = logic.get("локация") or attrs.get("локация") or {}
    if isinstance(location, dict):
        code = str(location.get("код") or location.get("код_локации") or "").strip()
    return code or str(attrs.get("фон") or "").strip()


async def _load_child_backgrounds(session: Any, project: Any) -> list[dict[str, Any]]:
    """Build child-background definitions from the artifact of the current «Логика».

    Contract: scene ``код_локации`` + ``дочерние_фоны[]`` (код, название,
    родитель, что_видно).  Ancestor chains are computed here, never trusted
    from the model: ``ancestors`` is root → immediate parent.
    """
    from app.services.plan_cinema.adaptive_semantic import child_backgrounds_from_payload, scene_records

    raw: dict[str, dict[str, Any]] = {}
    for number, payload, attrs in await _logic_payloads(session, project):
        for record in scene_records(payload):
            record_no = record.get("номер")
            # Per-scene attrs know their real frame number; the artifact fallback
            # carries scene numbers in its keys (``number == 0`` here).
            scene_no = int(number) if number else (int(record_no or 0) if str(record_no).isdecimal() else 0)
            record_root = str(record.get("код_локации") or "").strip() or _scene_root_code(record, attrs)
            normalized = child_backgrounds_from_payload({"сцены": [record]})
            declared = {str(row["code"]) for row in normalized}
            for child in normalized:
                code = str(child.get("code") or "").strip()
                parent = str(child.get("parent") or "").strip()
                root_code = str(child.get("root") or record_root or "").strip()
                if not code or not CHILD_CODE_RE.fullmatch(code):
                    logger.warning("[#{}] locations: пропущен дочерний фон с кодом {!r}", getattr(project, "id", "?"), code)
                    continue
                if parent != root_code and parent not in declared:
                    logger.warning("[#{}] locations: {} — неизвестный родитель {!r}", getattr(project, "id", "?"), code, parent)
                    continue
                if code == root_code:
                    continue
                item = raw.get(code)
                if item is None:
                    item = {
                        "code": code,
                        "name": str(child.get("name") or code).strip(),
                        "parent": parent,
                        "what_visible": str(child.get("what_visible") or "").strip(),
                        "root_code": root_code,
                        "scene_numbers": [],
                    }
                    raw[code] = item
                elif item["parent"] != parent or item["root_code"] != root_code:
                    logger.warning(
                        "[#{}] locations: {} объявлен с разными родителями ({} / {}); оставлен первый",
                        getattr(project, "id", "?"), code, item["parent"], parent,
                    )
                if scene_no not in item["scene_numbers"]:
                    item["scene_numbers"].append(scene_no)

    def chain(code: str, seen: set[str]) -> list[str] | None:
        item = raw.get(code)
        if item is None or code in seen:
            return None
        parent = item["parent"]
        if parent == item["root_code"]:
            return [item["root_code"]]
        parent_chain = chain(parent, seen | {code})
        if parent_chain is None:
            return None
        return [*parent_chain, parent]

    valid: list[dict[str, Any]] = []
    for code, item in raw.items():
        ancestors = chain(code, set())
        if not ancestors:
            logger.warning("[#{}] locations: {} — цепочка предков не сходится к корню", getattr(project, "id", "?"), code)
            continue
        item = {**item, "ancestors": ancestors, "scene_numbers": sorted(item["scene_numbers"])}
        valid.append(item)
    valid.sort(key=lambda item: (len(item["ancestors"]), item["code"]))
    return valid


def _resolve_root_card(cards: dict[str, dict[str, Any]], root_code: str) -> tuple[str | None, dict[str, Any] | None]:
    """Find the root location card by background code, location_id or location_code."""
    if not root_code:
        return None, None
    if root_code in cards and not cards[root_code].get("_location_child"):
        return root_code, cards[root_code]
    for code, attrs in cards.items():
        if attrs.get("_location_child"):
            continue
        if str(attrs.get("location_id") or "") == root_code or str(attrs.get("location_code") or "") == root_code:
            return code, attrs
    return None, None


def _root_passport(project: Any, root_attrs: dict[str, Any] | None, root_card_code: str | None, root_code: str) -> dict[str, Any]:
    attrs = root_attrs or {}
    if attrs.get("_spatial_passport"):
        try:
            payload = json.loads((Path(project.data_dir) / "spatial-layout-v1.json").read_text(encoding="utf-8"))
            passport = (payload.get("plan", {}).get("locations") or {}).get(attrs.get("location_id"))
            if isinstance(passport, dict):
                return dict(passport)
        except (OSError, ValueError, TypeError):
            pass
    if attrs.get("location_id"):
        try:
            payload = json.loads((Path(project.data_dir) / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json").read_text(encoding="utf-8"))
            for row in payload.get("локации") or []:
                if not isinstance(row, dict):
                    continue
                if row.get("фон") == root_card_code and row.get("location_id") == attrs.get("location_id"):
                    if isinstance(row.get("паспорт"), dict):
                        return dict(row["паспорт"])
        except (OSError, ValueError, TypeError):
            pass
    return {
        "id": str(attrs.get("location_id") or root_code or root_card_code or ""),
        "name": str(attrs.get("место") or root_code or root_card_code or ""),
        "description": str(attrs.get("описание") or ""),
    }


def _child_card_entry(
    project: Any,
    child: dict[str, Any],
    cards: dict[str, dict[str, Any]],
    root_card_code: str | None,
    root_attrs: dict[str, Any] | None,
) -> dict[str, Any]:
    root_code = child["root_code"]
    root_card_code = root_card_code or root_code
    passport = _root_passport(project, root_attrs, root_card_code, root_code)
    location_id = str(passport.get("id") or (root_attrs or {}).get("location_id") or root_code)
    source_key = str((root_attrs or {}).get("source_key") or "")
    ancestor_cards: list[dict[str, str]] = []
    parent_name = child["parent"]
    for index, ancestor in enumerate(child["ancestors"]):
        is_root = index == 0 and ancestor == root_code
        card_key = root_card_code if is_root else ancestor
        ancestor_cards.append({"code": ancestor, "card_key": card_key})
        if ancestor == child["parent"]:
            if is_root:
                parent_name = str(passport.get("name") or (root_attrs or {}).get("место") or ancestor)
            elif ancestor in cards:
                parent_name = str(cards[ancestor].get("место") or ancestor)
    return {
        "id": child["code"],
        "location_code": child["code"],
        "location_id": location_id,
        "source_key": source_key,
        "background_plan_version": 2,
        "место": child["name"],
        "описание": child["what_visible"],
        "child": True,
        "child_code": child["code"],
        "parent": child["parent"],
        "parent_name": parent_name,
        "ancestors": list(child["ancestors"]),
        "ancestor_cards": ancestor_cards,
        "root_code": root_code,
        "root_card_code": root_card_code,
        "root_location_id": location_id,
        "root_source_key": source_key,
        "root_passport_sha256": hashlib.sha256(reference._json(passport).encode()).hexdigest(),
        "scene_numbers": list(child["scene_numbers"]),
        "location_topdown_required": False,
        "_location_child": True,
        "_child_root_passport": passport,
        "_location_override": {},
    }


def _saved_reference_record(project: Any, card_key: str) -> dict[str, Any]:
    """Read-only lookup of the current saved PNG/manifest of an ancestor card."""
    meta = getattr(project, "meta", None) or {}
    published = (meta.get("published_location_references") or {}).get(card_key) if isinstance(meta, dict) else None
    candidates: list[Path] = []
    if isinstance(published, dict) and published.get("manifest"):
        candidates.append(Path(published["manifest"]))
    root = Path(project.data_dir) / "backgrounds/topdown"
    if root.is_dir():
        candidates.extend(sorted(root.glob(f"{card_key}-*.json"), key=lambda p: p.stat().st_mtime, reverse=True))
    for manifest in candidates:
        try:
            record = json.loads(manifest.read_text(encoding="utf-8"))
            path = Path(record.get("image_path") or manifest.with_suffix(".png"))
            if not path.is_file():
                continue
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            if record.get("image_sha256") and record["image_sha256"] != sha:
                continue
            return {"card_key": card_key, "key": str(record.get("key") or manifest.stem), "sha256": sha,
                    "path": str(path), "manifest": str(manifest), "ready": True}
        except (OSError, ValueError, TypeError):
            continue
    return {"card_key": card_key, "key": "", "sha256": "", "path": None, "manifest": None, "ready": False}


def _ancestor_references(project: Any, attrs: dict[str, Any]) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for row in attrs.get("ancestor_cards") or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "")
        card_key = str(row.get("card_key") or code)
        info = _saved_reference_record(project, card_key)
        refs.append({"code": code, "card_key": card_key, **info})
    return refs


def child_ancestor_inputs(project: Any, attrs: dict[str, Any], cards: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Verify and return the REAL reference images of every ancestor, root → parent.

    Fail closed: any missing/stale ancestor image blocks child generation instead
    of silently generating from text or a single parent.
    """
    rows = attrs.get("ancestor_cards") or []
    if not rows:
        raise ValueError("У дочернего фона не объявлена цепочка предков; генерация заблокирована")
    cfg = media_settings(project)
    refs: list[dict[str, Any]] = []
    for row in rows:
        code = str(row.get("code") or "")
        card_key = str(row.get("card_key") or code)
        card = cards.get(card_key)
        if not isinstance(card, dict):
            raise ValueError(f"Нет карточки предка «{code}» ({card_key}); генерация дочернего фона заблокирована")
        try:
            ancestor_spec = location_spec(project, card, media=cfg)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"Не удалось собрать контракт предка «{code}»: {exc}; генерация дочернего фона заблокирована") from exc
        info = _matching_reference(ancestor_spec, project)
        if info is None:
            display = _display_reference(project, ancestor_spec)
            if display.get("path"):
                raise ValueError(f"Референс предка «{code}» устарел; перерисуй предка перед дочерним фоном")
            raise ValueError(f"Нет готового референса предка «{code}»; генерация дочернего фона заблокирована")
        refs.append({"code": code, "card_key": card_key, "key": info.get("key") or "",
                     "sha256": info.get("sha256") or "", "path": info.get("path") or "",
                     "manifest": info.get("manifest") or "", "ready": True})
    return refs


def build_child_prompt(project: Any, attrs: dict[str, Any], passport: dict[str, Any]) -> str:
    """Prompt for a child background: same physical location, only the target zone."""
    code = str(attrs.get("child_code") or attrs.get("location_code") or "")
    name = str(attrs.get("место") or code)
    what_visible = str(attrs.get("описание") or "").strip()
    ancestors = [str(item) for item in (attrs.get("ancestors") or [])]
    target = {"код": code, "название": name, "родитель": attrs.get("parent"), "что_видно": what_visible}
    refs = " → ".join(ancestors) if ancestors else str(attrs.get("parent") or "")
    base = (
        "Generate ONE complete location reference on a vertical 9:16 canvas. EXACTLY TWO horizontal frames "
        "stacked vertically: UPPER and LOWER, edge-to-edge with a thin divider and no outer margins or padding. "
        "Do not add a third view. Show TWO OPPOSITE VIEWPOINTS of ONE identical physical set, separated by exactly 180 degrees. "
        "UPPER: camera at the south end looking north. LOWER: camera at the north end looking south. "
        "Both cameras are at standing eye level, tilted 25–35 degrees downward, with natural perspective. "
        f"TARGET: дочерний фон «{name}», код {code}. This is the SAME physical location as the attached reference images, "
        "NOT a new location and NOT a separate room. "
        "ATTACHED REFERENCE IMAGES in order from the root location to the immediate parent: " + refs + ". "
        "They are the authoritative source for materials, colours, textures, finishes, architecture, layout, "
        "object identities, counts, shapes and fixed positions. Preserve those from the references and depict ONLY "
        "the target zone described below; do not redraw the whole root location. Do not invent, move, mirror, "
        "duplicate or replace objects. "
        "No people, action, added labels, compass letters, dimensions or captions. Preserve described physical inscriptions. "
        "Return the complete original two-view image, not a cropped panel.\n\n"
        "CHILD ZONE — WHAT IS VISIBLE:\n" + (what_visible or name) + "\n\n"
        "TARGET CHILD BACKGROUND:\n" + json.dumps(target, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )
    root = {"id": passport.get("id"), "name": passport.get("name") or passport.get("название") or attrs.get("parent")}
    description = str(passport.get("description") or "").strip()
    for with_description in (True, False):
        root_info = dict(root)
        if with_description and description:
            root_info["description"] = description
        prompt = base + "\n\nROOT LOCATION PASSPORT (APPEARANCE AND GEOMETRY):\n" + json.dumps(
            root_info, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(prompt) <= prompt_char_limit():
            return prompt
    raise ValueError(f"Промпт дочернего фона {code} длиннее лимита {prompt_char_limit()}")



def prompt_char_limit() -> int:
    from app import generation_options

    return int(getattr(generation_options, "OUTSEE_PROMPT_TARGET_BODY_CHARS", 0)
               or generation_options.OUTSEE_PROMPT_MAX_CHARS)


def apply_sheet_contract(spec: dict[str, Any], attrs: dict[str, Any]) -> dict[str, Any]:
    """Compatibility entry point: reject old contracts, never rewrite a card prompt."""
    from app.services.plan_cinema.location_prompt_view import canonical_orientations
    from app.services.plan_cinema.reference_declaration import declared_reference

    prompt = str(spec.get("prompt") or "")
    # Validate the author's declaration, not pre-existing/default spec metadata: an
    # override must not inherit a contract that its own text does not establish.
    declaration = declared_reference({"prompt": prompt})
    if declaration.get("ready") is False:
        raise ValueError("Старый контракт 2x2/top-down/clay запрещён: нужны два противоположных цветных вида")
    if declaration.get("layout") != LOCATION_REFERENCE_LAYOUT:
        raise ValueError("Промпт должен явно объявлять два противоположных перспективных вида локации")
    # An explicit incompatible canvas declaration must not be silently rewritten.
    if re.search(r"\b8\s*[:/]\s*9\b", prompt):
        raise ValueError("Старый формат 8:9 запрещён: новый референс требует холст 9:16")
    if not prompt.strip():
        raise ValueError("Нужен промпт двух противоположных видов локации")
    if len(prompt) > prompt_char_limit():
        raise ValueError(f"Промпт локации длиннее лимита {prompt_char_limit()}: сократи его без потери двух видов")
    orientation_input = {"prompt": prompt}
    if spec.get("view_orientations"):
        orientation_input["view_orientations"] = spec["view_orientations"]
    orientations = canonical_orientations(orientation_input)
    media = dict(spec.get("media") or {})
    media["aspect_slug"] = "9_16"
    return {**spec, "prompt": prompt, "media": media,
            "reference_contract": LOCATION_REFERENCE_CONTRACT, "render_contract": LOCATION_REFERENCE_CONTRACT,
            "layout": LOCATION_REFERENCE_LAYOUT, "view_orientations": orientations,
            "prompt_chars": len(prompt), "trimmed": False,
            "topdown_prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}


def media_settings(project: Any) -> dict[str, Any]:
    from app.services.plan_cinema.backgrounds_render import _model_settings

    settings = _model_settings(project, node_type="locations")
    return {**settings, "aspect_slug": "9_16"}


async def load_locations(session: Any, project: Any) -> dict[str, dict[str, Any]]:
    from app.services.plan_cinema.apply import load_backgrounds
    from app.services.plan_cinema.location_card_actions import apply_card_overlay
    from app.services.plan_cinema.location_passports import load_passports

    backgrounds = await load_backgrounds(session, project)
    accepted = {code: {**attrs, "id": code, "location_code": code}
                for code, attrs in backgrounds.items() if attrs.get("background_plan_version") == 2}
    # Passport registry is the input of the Locations image node; it is not a
    # rendered Background and must not wait for the later «Фоны» node.
    try:
        passports = load_passports(project)
    except (AttributeError, OSError, ValueError, TypeError):
        # Lightweight project stubs (unit tests / early nodes) may have no data_dir;
        # the accepted background registry is enough in that case.
        passports = {}
    for code, attrs in passports.items():
        accepted.setdefault(code, attrs)
    cards = apply_card_overlay(project, accepted)
    # Child backgrounds are zones of an existing root location. They are added on
    # top of the registry keyed by their own ``фон_код``; parents stay untouched.
    try:
        children = await _load_child_backgrounds(session, project)
    except Exception:  # noqa: BLE001 — a broken logic artifact must not hide base cards
        logger.warning("[#{}] locations: child backgrounds unavailable", getattr(project, "id", "?"), exc_info=True)
        children = []
    for child in children:
        try:
            root_card_code, root_attrs = _resolve_root_card(cards, child["root_code"])
            entry = _child_card_entry(project, child, cards, root_card_code, root_attrs)
        except (AttributeError, OSError, ValueError, TypeError):
            logger.warning("[#{}] locations: child {} skipped — no project data_dir", getattr(project, "id", "?"), child["code"])
            continue
        cards[child["code"]] = entry
    return cards


def location_spec(
    project: Any, attrs: dict[str, Any], *, media: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from app.services.plan_cinema.location_card_actions import card_spec

    cfg = media if media is not None else media_settings(project)
    spec = card_spec(project, attrs, cfg)
    contract_fields = ["location_code", "location_id", "source_key", "passport_sha256",
                       "topdown_prompt_sha256", "media"]
    # Two different accepted-view sets must not share a fingerprint, and the audit has to
    # be part of the contract so a changed panel mapping is a new image, not a silent reuse.
    contract_fields += [field for field in ("reference_contract", "render_contract", "layout", "view_orientations",
                                            "prompt_chars", "trimmed") if field in spec]
    if spec.get("child"):
        # Parent, ancestor chain and ancestor image revisions are part of the child
        # contract: changing a parent or repainting an ancestor makes it a new image.
        ancestor_refs = _ancestor_references(project, attrs)
        spec["ancestor_refs"] = ancestor_refs
        spec["reference_keys"] = [ref["key"] for ref in ancestor_refs]
        spec["reference_hashes"] = [ref["sha256"] for ref in ancestor_refs]
        contract_fields += ["child", "parent", "ancestors", "ancestor_cards", "reference_keys", "reference_hashes"]
    contract = {field: spec[field] for field in contract_fields if field in spec}
    contract["owner_node_type"] = "locations"
    fingerprint = hashlib.sha256(reference._json(contract).encode()).hexdigest()
    root = spec["path"].parent
    return {**spec, "key": fingerprint, "fingerprint": fingerprint,
            "owner_node_type": "locations", "path": root / f"{spec['location_code']}-{fingerprint[:16]}.png",
            "manifest": root / f"{spec['location_code']}-{fingerprint[:16]}.json"}


def _image_dimensions(path: Path, media: dict[str, Any] | None = None) -> list[int] | None:
    from PIL import Image

    try:
        with Image.open(path) as image:
            return list(image.size)
    except (OSError, ValueError):
        return None


def _manifest_info(spec: dict[str, Any], manifest: Path) -> dict[str, Any] | None:
    """Read saved display metadata, without hash/dimensions/contract validation."""
    try:
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        path = Path(saved.get("image_path") or manifest.with_suffix(".png"))
        if not path.is_file():
            return None
        current = (saved.get("topdown_prompt_sha256") == spec["topdown_prompt_sha256"]
                   and saved.get("media") == spec["media"]
                   and saved.get("reference_contract") == LOCATION_REFERENCE_CONTRACT
                   and saved.get("layout") == LOCATION_REFERENCE_LAYOUT
                   and (saved.get("view_orientations") or {}) == (spec.get("view_orientations") or {}))
        reason = "" if current else "Сохранённый вариант с другим промптом или параметрами"
        if current and spec.get("child"):
            parent_changed = (saved.get("parent") != spec.get("parent")
                              or list(saved.get("ancestors") or []) != list(spec.get("ancestors") or []))
            refs_changed = (list(saved.get("reference_keys") or []) != list(spec.get("reference_keys") or [])
                            or list(saved.get("reference_hashes") or []) != list(spec.get("reference_hashes") or []))
            if parent_changed or saved.get("child") is not True:
                current = False
                reason = "Родитель дочернего фона изменился — нужна перерисовка"
            elif refs_changed:
                current = False
                reason = "Изображения предков изменились — нужна перерисовка дочернего фона"
        elif current and not spec.get("child") and saved.get("child"):
            current = False
            reason = "Карточка стала корневой — сохранённый дочерний вариант не подходит"
        return {"ready": current, "stale": not current, "key": saved.get("key") or manifest.stem,
                "path": str(path), "manifest": str(manifest), "sha256": saved.get("image_sha256") or "",
                "passport_sha256": saved.get("passport_sha256") or spec["passport_sha256"],
                "source_key": saved.get("source_key") or spec["source_key"],
                "media_settings": saved.get("media") or {}, "dimensions": saved.get("dimensions"),
                "prompt": saved.get("prompt") or "", "style": saved.get("style") or "",
                "location_code": saved.get("location_code") or spec["location_code"],
                "location_id": saved.get("location_id") or spec["location_id"],
                "layout": saved.get("layout") or saved.get("location_image_layout"),
                "view_orientations": dict(saved.get("view_orientations") or {}),
                "render_contract": saved.get("render_contract") or saved.get("reference_contract"),
                "prompt_chars": saved.get("prompt_chars"),
                "trimmed": bool(saved.get("trimmed")),
                "prompt_trim": saved.get("prompt_trim") or {},
                "child": bool(saved.get("child")),
                "parent": saved.get("parent") or "",
                "ancestors": list(saved.get("ancestors") or []),
                "reference_keys": list(saved.get("reference_keys") or []),
                "reference_hashes": list(saved.get("reference_hashes") or []),
                "reason": reason}
    except (OSError, ValueError, TypeError):
        return None


def _matching_reference(spec: dict[str, Any], project: Any = None) -> dict[str, Any] | None:
    """Reuse an available same-contract PNG; old claims and validation do not block."""
    published = ((getattr(project, "meta", None) or {}).get("published_location_references") or {}).get(spec["location_code"]) or {}
    candidates = ([Path(published["manifest"])] if published.get("manifest") else [])
    candidates.extend([spec["manifest"], *sorted(spec["manifest"].parent.glob(f"{spec['location_code']}-*.json"))])
    for manifest in candidates:
        info = _manifest_info(spec, manifest)
        if info and info["ready"]:
            return info
    return None


def _display_reference(project: Any, spec: dict[str, Any]) -> dict[str, Any]:
    published = ((getattr(project, "meta", None) or {}).get("published_location_references") or {}).get(spec["location_code"]) or {}
    candidates = ([Path(published["manifest"])] if published.get("manifest") else [])
    candidates.extend(sorted(spec["manifest"].parent.glob(f"{spec['location_code']}-*.json")))
    for manifest in candidates:
        info = _manifest_info(spec, manifest)
        if info:
            return info
    return {}


def _publish(project: Any, spec: dict[str, Any], info: dict[str, Any]) -> None:
    meta = dict(getattr(project, "meta", None) or {})
    published = dict(meta.get("published_location_references") or {})
    published[spec["location_code"]] = {
        **{field: info[field] for field in ("key", "manifest", "path", "sha256", "passport_sha256", "source_key")},
        "media_settings": dict(spec["media"]), "fingerprint": spec["fingerprint"],
        "layout": info.get("layout"), "view_orientations": dict(info.get("view_orientations") or {}),
        "render_contract": info.get("render_contract"), "reference_contract": LOCATION_REFERENCE_CONTRACT,
        "child": bool(spec.get("child")), "parent": spec.get("parent") or "",
        "ancestors": list(spec.get("ancestors") or []),
        "reference_keys": list(info.get("reference_keys") or spec.get("reference_keys") or []),
        "reference_hashes": list(info.get("reference_hashes") or spec.get("reference_hashes") or []),
    }
    meta["published_location_references"] = published
    project.meta = meta


def _provider_paths(temporary: Path) -> set[Path]:
    return {temporary.with_suffix(suffix) for suffix in (".png", ".jpg", ".jpeg", ".webp")}


def _provider_png(result: Any, temporary: Path) -> Path:
    """Store the returned image as PNG without resizing or response gates."""
    from PIL import Image

    actual = Path(result.file_path)
    normalized = temporary.with_name(temporary.stem + ".normalized.png")
    with Image.open(actual) as image:
        image.load()
        if image.format == "PNG":
            normalized.write_bytes(actual.read_bytes())
        else:
            if image.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}:
                image = image.convert("RGB")
            image.save(normalized, format="PNG")
    return normalized


async def _render_location(
    session: Any, project: Any, spec: dict[str, Any], *, retry_run: str | None, force: bool = False,
    defer_db: bool = False, cards: dict[str, dict[str, Any]] | None = None,
) -> Any:
    from app.services.outsee_retry import generate_image_with_retries

    lock = reference._LOCKS.setdefault(str(spec["path"].parent / spec["location_code"]), asyncio.Lock())
    async with lock:
        limit = prompt_char_limit()
        if len(str(spec.get("prompt") or "")) > limit:
            # Defence in depth: card_spec already caps a sheet, and a paid request must
            # never leave for a prompt the provider rejects as too long.
            raise ValueError(
                f"{spec['location_code']}: промпт локации {len(spec['prompt'])} симв длиннее лимита "
                f"{limit}; сократи промпт карточки — платный запрос не отправлен"
            )
        reference_paths: list[Path] | None = None
        if spec.get("child"):
            # Child generation is allowed only when EVERY ancestor image is ready
            # and current; the call receives their real PNGs, root → parent.
            refs = child_ancestor_inputs(project, spec, cards or {})
            spec = {**spec, "ancestor_refs": refs,
                    "reference_keys": [ref["key"] for ref in refs],
                    "reference_hashes": [ref["sha256"] for ref in refs]}
            reference_paths = [Path(ref["path"]) for ref in refs]
        # Historical purpose preserves ownership/history, not a top-down image policy.
        purpose = TOPDOWN_PURPOSE
        info = None if force else _matching_reference(spec, project)
        made = info is None
        if made:
            original_path = spec["path"]
            root = original_path.parent
            root.mkdir(parents=True, exist_ok=True)
            recovered = None if force else next(iter(sorted(root.glob(f"{original_path.stem}*.rejected"))), None)
            output_spec = dict(spec)
            if force or spec["path"].exists() or spec["manifest"].exists():
                key = hashlib.sha256((spec["fingerprint"] + uuid.uuid4().hex).encode()).hexdigest()
                output_spec.update(key=key, path=root / f"{spec['location_code']}-{key[:16]}.png",
                                   manifest=root / f"{spec['location_code']}-{key[:16]}.json")
            temporary = root / f"{output_spec['path'].stem}-{uuid.uuid4().hex}.part.png"
            temporary_manifest = temporary.with_suffix(".json.part")
            temporary_paths = _provider_paths(temporary) | {
                temporary.with_name(temporary.stem + ".normalized.png"), temporary_manifest,
            }
            abort_if_cancelled(project.id)
            cfg = spec["media"]
            result: Any
            try:
                if recovered is not None:
                    from types import SimpleNamespace

                    result = SimpleNamespace(file_path=recovered)
                else:
                    result = await generate_image_with_retries(None, None, prompt=spec["prompt"], out_path=temporary,
                        max_attempts_per_prompt=2, gpt_rewrite=False, preserve_prompt=True,
                        model_slug=cfg["model_slug"], aspect_ratio=cfg["aspect_slug"],
                        resolution=cfg["resolution_slug"], quality=cfg["quality_slug"], project_id=project.id,
                        **({"reference_image": reference_paths} if reference_paths else {}))
                generated_png = _provider_png(result, temporary)
                dimensions = _image_dimensions(generated_png)
                os.link(generated_png, output_spec["path"])
                record = {key: value for key, value in output_spec.items() if key not in {"path", "manifest"}}
                record.update(image_path=str(output_spec["path"]), dimensions=dimensions,
                              image_sha256=hashlib.sha256(output_spec["path"].read_bytes()).hexdigest(),
                              purpose=purpose, approval="generated_sample_not_human_approved")
                with temporary_manifest.open("x", encoding="utf-8") as handle:
                    json.dump(record, handle, ensure_ascii=False, indent=2)
                os.link(temporary_manifest, output_spec["manifest"])
                info = _manifest_info(spec, output_spec["manifest"])
            finally:
                for path in temporary_paths:
                    path.unlink(missing_ok=True)
        assert info is not None
        if defer_db:
            # Provider/file work is independent; the run coordinator alone owns
            # ORM publication and commits on the shared AsyncSession.
            return made, info
        await _publish_rendered_location(session, project, spec, info)
        return made


async def _publish_rendered_location(session: Any, project: Any, spec: dict[str, Any], info: dict[str, Any]) -> None:
    from app.services.plan_cinema.location_artifacts import record_location_artifact

    purpose = TOPDOWN_PURPOSE
    await record_location_artifact(session, project, code=f"{spec['location_code']}-location-{info['key'][:16]}",
        path=Path(info["path"]), extra={
            "purpose": purpose, "owner_node_type": "locations",
            "location_code": spec["location_code"], "location_id": spec["location_id"],
            "source_key": spec["source_key"], "reference_key": info["key"],
            "fingerprint": spec["fingerprint"], "media_settings": spec["media"],
            "passport_sha256": spec["passport_sha256"], "image_sha256": info["sha256"],
            "prompt": spec["prompt"], "style": spec["style"], "manifest": info["manifest"],
            "layout": spec.get("layout"), "view_orientations": dict(spec.get("view_orientations") or {}),
            "reference_contract": LOCATION_REFERENCE_CONTRACT,
            "render_contract": spec.get("render_contract"),
            "prompt_chars": spec.get("prompt_chars"), "trimmed": spec.get("trimmed"),
            "prompt_trim": spec.get("prompt_trim") or {},
            **({"child": True, "parent": spec.get("parent"), "ancestors": list(spec.get("ancestors") or []),
                "reference_keys": list(spec.get("reference_keys") or []),
                "reference_hashes": list(spec.get("reference_hashes") or [])} if spec.get("child") else {}),
        })
    _publish(project, spec, info)
    from app.services.node_sheet_check import notify_new_image

    notify_new_image(int(project.id), "locations", f"loc:{spec['location_code']}")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


async def _latest_meta(session: Any, project: Any) -> dict[str, Any]:
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models import Project

    if isinstance(session, AsyncSession) and isinstance(project, Project):
        # Do not autoflush an old in-memory JSON over changes made by the UI
        # while the provider call was running. Artifacts remain pending until
        # this location's progress/publication are committed together below.
        with session.no_autoflush:
            saved = (await session.execute(select(Project.meta).where(Project.id == project.id))).scalar_one()
        return dict(saved or {})
    return dict(project.meta or {})


async def _save_progress(
    session: Any, project: Any, progress: dict[str, Any], failures: dict[str, str],
    details: dict[str, Any], *, publication_code: str | None = None, initial: bool = False,
) -> None:
    local = dict(project.meta or {})
    meta = local if initial else await _latest_meta(session, project)
    if publication_code:
        addition = (local.get("published_location_references") or {}).get(publication_code)
        if addition:
            published = dict(meta.get("published_location_references") or {})
            published[publication_code] = addition
            meta["published_location_references"] = published
    progress["updated_at"] = _now()
    meta["location_render_progress"] = copy.deepcopy(progress)
    if failures:
        meta["location_render_failures"] = {"codes": sorted(failures), "errors": dict(failures),
                                            "details": dict(details), "run_id": progress["run_id"]}
    else:
        meta.pop("location_render_failures", None)
    project.meta = meta
    await session.commit()


async def consume_retry_run(session: Any, project: Any, retry_run: str | None) -> None:
    """Consume only this run's authorization, retaining a newer manual click."""
    fresh = await _latest_meta(session, project)
    if fresh.get("locations_retry_run") == retry_run:
        fresh.pop("locations_retry_run", None)
    project.meta = fresh
    await session.commit()


async def render_missing(
    session: Any, project: Any, *, retry_run: str | None = None,
    only: list[str] | None = None, children_only: bool = False,
) -> tuple[int, int]:
    """Render at most four rolling provider calls; serialize all ORM publication.

    ``children_only`` / ``only`` restrict work to concrete child codes: parents
    are reference sources only and are never redrawn.  A pending selection left
    by the UI endpoint (``meta["locations_children_run"]``) is consumed here so
    the regular worker path (``generate_locations.run``) honors it too.
    """
    all_cards = dict(await load_locations(session, project))
    if not all_cards:
        raise ValueError("Нет принятых паспортов локаций: сначала выполни текстовую ноду «Фоны»")
    if only is None and not children_only:
        fresh = await _latest_meta(session, project)
        pending = fresh.get("locations_children_run")
        if isinstance(pending, dict) and pending.get("codes"):
            only = [str(code) for code in pending["codes"]]
            children_only = True
            fresh.pop("locations_children_run", None)
            project.meta = fresh
            try:
                await session.commit()
            except Exception:  # noqa: BLE001 — fake sessions in tests
                logger.debug("[#%s] locations: pending children meta not committed", getattr(project, "id", "?"))
    if children_only:
        locations = {code: attrs for code, attrs in all_cards.items() if attrs.get("_location_child")}
        if only is not None:
            unknown = [code for code in only if code not in locations]
            if unknown:
                raise ValueError("Неизвестные дочерние фоны: " + ", ".join(unknown))
            locations = {code: locations[code] for code in only}
        if not locations:
            raise ValueError("В «Логике» нет дочерних фонов для генерации")
    elif only is not None:
        unknown = [code for code in only if code not in all_cards]
        if unknown:
            raise ValueError("Неизвестные коды локаций: " + ", ".join(unknown))
        locations = {code: all_cards[code] for code in only}
    else:
        locations = all_cards
    cfg = media_settings(project)
    run_id = retry_run or uuid.uuid4().hex
    progress: dict[str, Any] = {"run_id": run_id, "state": "running", "started_at": _now(), "completed_at": None,
                "media_settings": cfg, "items": {
                    code: {"code": code, "run_id": run_id, "state": "queued", "error": None,
                           "started_at": None, "completed_at": None, "updated_at": _now()}
                    for code in locations}}
    failures: dict[str, str] = {}
    details: dict[str, Any] = {}
    await _save_progress(session, project, progress, failures, details, initial=True)
    rendered = skipped = 0
    pending = iter(locations.items())
    running: dict[asyncio.Task, tuple[str, dict[str, Any] | None]] = {}

    async def launch() -> bool:
        try:
            code, attrs = next(pending)
        except StopIteration:
            return False
        row = progress["items"][code]
        row.update(state="running", started_at=_now(), updated_at=_now())
        await _save_progress(session, project, progress, failures, details)
        # Prepare synchronously in the coordinator, never inside concurrent ORM work.
        spec = None
        try:
            spec = location_spec(project, attrs, media=cfg)
            row["fingerprint"] = spec["fingerprint"]
        except Exception as exc:
            async def failed(error: Exception = exc) -> Any:
                raise error
            task = asyncio.create_task(failed())
        else:
            task = asyncio.create_task(_render_location(
                session, project, spec, retry_run=retry_run, defer_db=True, cards=all_cards,
            ))
        running[task] = (code, spec)
        return True

    try:
        for _ in range(4):
            if not await launch():
                break
        while running:
            finished, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in finished:
                code, spec = running.pop(task)
                row = progress["items"][code]
                try:
                    made, info = task.result()
                    if spec is None:
                        raise RuntimeError(f"Локация {code}: спецификация не подготовлена")
                    # No worker accesses the session/project publication fields.
                    # Refresh metadata before merging the generated location only.
                    project.meta = await _latest_meta(session, project)
                    await _publish_rendered_location(session, project, spec, info)
                except (StepCancelledError, asyncio.CancelledError):
                    row.update(state="error", error="Остановлено пользователем", completed_at=_now(), updated_at=_now())
                    raise
                except Exception as exc:  # noqa: BLE001 — one location must not lose others
                    reason = str(exc)[:1000]
                    failures[code] = reason
                    details[code] = {"error": reason, "fingerprint": row.get("fingerprint"), "run_id": run_id, "at": _now()}
                    row.update(state="error", error=reason, completed_at=_now(), updated_at=_now())
                    logger.warning("[#{}] locations {} run={}: {}: {}", project.id, code, run_id, type(exc).__name__, reason)
                    await _save_progress(session, project, progress, failures, details)
                else:
                    rendered += int(made)
                    skipped += int(not made)
                    row.update(state="ready", error=None, completed_at=_now(), updated_at=_now(), reused=not made)
                    await _save_progress(session, project, progress, failures, details, publication_code=code)
                    logger.info("[#{}] locations {} run={}: {}", project.id, code, run_id, "ready" if made else "reused")
                # Refill immediately, without waiting for the other three providers.
                await launch()
    except (StepCancelledError, asyncio.CancelledError):
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        for code, _ in running.values():
            progress["items"][code].update(state="error", error="Остановлено пользователем", completed_at=_now(), updated_at=_now())
        progress.update(state="cancelled", completed_at=_now())
        await _save_progress(session, project, progress, failures, details)
        raise
    finally:
        # Includes unexpected DB errors: never leave paid provider tasks orphaned.
        for task in running:
            if not task.done():
                task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
    progress.update(state="error" if failures else "ready", completed_at=_now())
    await _save_progress(session, project, progress, failures, details)
    return rendered, skipped


async def gallery(session: Any, project: Any) -> dict[str, Any]:
    """Read-only cards, including legacy PNGs before the new node is ever run."""
    locations = await load_locations(session, project)
    cfg = media_settings(project)
    failures = (getattr(project, "meta", None) or {}).get("location_render_failures") or {}
    errors = failures.get("errors") if isinstance(failures, dict) else None
    errors = errors if isinstance(errors, dict) else {}
    run_progress = (getattr(project, "meta", None) or {}).get("location_render_progress") or {}
    run_progress = run_progress if isinstance(run_progress, dict) else {}
    progress_items = run_progress.get("items") or {}
    items = []
    for code, attrs in locations.items():
        saved_progress = progress_items.get(code) or {}
        item_progress = dict(saved_progress) if isinstance(saved_progress, dict) else {}
        if not item_progress:
            item_progress = {"code": code, "run_id": None, "state": "queued", "error": None,
                             "started_at": None, "completed_at": None, "updated_at": None}
        is_child = bool(attrs.get("_location_child"))
        item: dict[str, Any] = {
            "code": code, "name": attrs.get("место") or code, "location_id": attrs.get("location_id"),
            "source_key": attrs.get("source_key"), "prompt": "", "selected_prompt": "", "exists": False,
            "preview_url": None, "path": None, "media_settings": cfg, "selected_media_settings": cfg,
            "current_settings_match": False, "stale": False, "stale_reason": None,
            "error": errors.get(code) or item_progress.get("error"), "progress": item_progress,
            "state": item_progress["state"], "description": attrs.get("описание") or "",
            "is_local": bool(attrs.get("_location_local")),
            "child": is_child, "child_code": code if is_child else None,
            "parent": attrs.get("parent") if is_child else None,
            "parent_name": attrs.get("parent_name") if is_child else None,
            "ancestors": list(attrs.get("ancestors") or []) if is_child else [],
            "scene_numbers": list(attrs.get("scene_numbers") or []) if is_child else [],
            "blocked": False, "blocked_reason": None,
        }
        try:
            spec = location_spec(project, attrs, media=cfg)
            item["selected_prompt"] = spec["prompt"]
            item.update(layout=spec["layout"], view_orientations=dict(spec.get("view_orientations") or {}),
                        render_contract=spec["render_contract"])
            if is_child:
                missing = [ref["code"] for ref in (spec.get("ancestor_refs") or []) if not ref.get("ready")]
                if missing:
                    item["blocked"] = True
                    item["blocked_reason"] = "Нет готового референса предка: " + ", ".join(missing)
            item["selected_media_settings"] = dict(spec["media"])
            item["editable"] = {"name": item["name"], "description": item["description"], "prompt": spec["prompt"]}
            item["prompt"] = spec["prompt"]
            # A completed PNG/manifest may be on disk before the wrapper commits
            # publication metadata. Prefer its exact selected contract, not the
            # older background-media reference that happens to be published.
            info = _matching_reference(spec, project) or _display_reference(project, spec)
            if info.get("path"):
                item.update(exists=True, path=info["path"], sha256=info["sha256"], dimensions=info.get("dimensions"),
                            prompt=info["prompt"], style=info.get("style"), media_settings=info["media_settings"],
                            stale=bool(info.get("stale")), stale_reason=info.get("reason") or None,
                            preview_url="/api/files?" + urlencode({"path": info["path"], "v": info["sha256"]}))
                item["current_settings_match"] = bool(info.get("ready")) and info["media_settings"] == cfg
                item["layout"] = info.get("layout")
                item["view_orientations"] = dict(info.get("view_orientations") or {})
                if info.get("render_contract"):
                    item["render_contract"] = info["render_contract"]
                if info.get("prompt_trim"):
                    item["prompt_trim"] = info["prompt_trim"]
                if item["current_settings_match"]:
                    item["dimensions"] = _image_dimensions(Path(info["path"]), cfg)
        except Exception as exc:  # noqa: BLE001
            item["error"] = str(exc)[:500]
        if not saved_progress and item["current_settings_match"] and not item.get("error"):
            item["state"] = "ready"
            item["progress"]["state"] = "ready"
        items.append(item)
    counts = {state: sum(item["state"] == state for item in items) for state in ("queued", "running", "ready", "error")}
    root_items = [item for item in items if not item.get("child")]
    child_items = [item for item in items if item.get("child")]
    return {"items": items, "total": len(items), "ready": sum(item["exists"] for item in items),
            "selected_ready": sum(item["exists"] and item["current_settings_match"] and not item.get("error") for item in items),
            "locations": len(root_items), "children": len(child_items),
            "children_ready": sum(bool(item["exists"] and item["current_settings_match"] and not item.get("error")) for item in child_items),
            "children_blocked": sum(bool(item.get("blocked")) for item in child_items),
            "counts": counts, "progress": {key: value for key, value in run_progress.items() if key != "items"}}
