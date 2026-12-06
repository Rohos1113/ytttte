"""One passport-derived top-down sample per location, reused as a real image reference."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any

_LOCKS: dict[str, asyncio.Lock] = {}


def set_reference_retry_run(project: Any, *, explicit_ui_start: bool) -> None:
    """A new human click authorizes at most one missing-reference request per location."""
    import uuid

    meta = dict(getattr(project, "meta", None) or {})
    if explicit_ui_start:
        meta["background_reference_retry_run"] = uuid.uuid4().hex
    else:
        meta.pop("background_reference_retry_run", None)
    project.meta = meta


UNTEXTURED_REFERENCE_CONTRACT = "untextured_geometry_v1"
#: A Locations image may instead be one approved 2x2 sheet of accepted views. Both
#: contracts are valid current references; a sheet is never a top-down geometry proxy.
SHEET_REFERENCE_CONTRACT = "location_views_2x2"
READY_REFERENCE_CONTRACTS = (UNTEXTURED_REFERENCE_CONTRACT, SHEET_REFERENCE_CONTRACT)

REFERENCE_INSTRUCTION = (
    "CRITICAL SEPARATION OF GEOMETRY AND APPEARANCE:\n"
    "ATTACHED IMAGE 1 IS THE CANONICAL TOP-DOWN SAMPLE of this exact location — a LAYOUT AND "
    "GEOMETRY REFERENCE ONLY. Its grey/beige fills are arbitrary placeholders, NOT the actual "
    "colours or materials; its flat surfaces, light and rendering style are placeholders too. "
    "Never transfer them into the output. Use it ONLY to fix object "
    "identity, count, position, orientation, silhouette, proportions and every wall/window/door/"
    "furniture relationship. Reproject this SAME set from the four cameras below: do not move, "
    "mirror, replace or reshape objects, and do not reinterpret a landmark as screen-left from "
    "another view. Only camera/framing and an explicitly required state/light may change. Restore "
    "normal walls/ceiling; do not paint a roofless plan inside a panel. Occlusion changes "
    "visibility, not the set: every reference object inside the view and not physically occluded "
    "must remain, even if unnamed; do not tighten the crop or move the camera to hide objects, and "
    "objects outside the view stay outside. Geometry comes from the image; surface appearance and "
    "lighting come EXCLUSIVELY from the appearance text, the accepted panel descriptions and the "
    "STYLE block below — REPLACE ALL placeholder surfaces, never a clay render or grey blockout. "
    "Do not add props, damage or decoration "
    "to fake detail. Keep the same independently chosen materials and object colours across all "
    "four panels, respecting each panel's required light/state."
)

NO_REFERENCE_INSTRUCTION = (
    "NO REFERENCE IMAGE IS SUPPLIED WITH THIS REQUEST.\n"
    "Build the set's geometry ONLY from the accepted panel descriptions below. Fix every wall, "
    "door, window, furniture item and landmark ONCE, in one consistent 3D layout, then reuse that "
    "same layout in all four panels. The landmark and side relations written in the panels are "
    "authoritative: the same object stays on the same side of the same wall in every panel, "
    "visible only when its camera sees it. Do not invent extra rooms, doors, windows, furniture or "
    "decoration, do not mirror the set between panels and do not redesign it per panel. Never "
    "assume or describe an attached reference image."
)

PANEL_REFERENCE_INSTRUCTION = (
    "ATTACHED IMAGE 1 IS ONE PANEL OF THIS LOCATION'S APPROVED 2x2 REFERENCE SHEET — "
    "the accepted appearance and geometry of exactly THIS camera view. "
    "Keep its architecture, object identities, counts, shapes, proportions, materials, colours "
    "and fixed positions identical; only the explicitly requested state/light may differ. "
    "Do NOT transfer the other three panels or the 2x2 grid layout into the output: "
    "the result must be ONE full-frame image of ONE view, not a sheet, collage or contact sheet. "
    "Do not add, move, mirror, replace or reshape objects, and do not change the specified camera. "
    "Every visible reference object that is not physically occluded must stay visible. "
    "No panel captions, numbers, borders or added text; preserve required physical inscriptions."
)

APPROVED_LOCATION_INSTRUCTION = (
    "CRITICAL: THE ATTACHED IMAGE IS THE APPROVED LOCATION REFERENCE - the accepted geometry, "
    "materials and colours of exactly THIS location, shown from two opposite ends of the same set.\n"
    "Match it: same architecture and proportions, same door and opening positions on the same walls, "
    "same object identities, counts, shapes, sizes and fixed positions, same materials, colours and "
    "finishes. Do not add, omit, move, mirror, swap or substitute any object, and do not invent rooms, "
    "furniture or props. If an object is listed in the text but hard to see in the reference, keep it "
    "exactly as the text describes.\n"
    "Do NOT copy the reference's vertical two-frame layout, its framing, its borders or its captions "
    "into the output: the output canvas is a 2x2 sheet of the four cameras specified below, one image "
    "per panel. The reference fixes the SET and how it looks, the panel text fixes each camera and any "
    "required state or light; never turn the output into the reference's own layout."
)

OVERVIEW_REFERENCE_INSTRUCTION = (
    "CRITICAL: THE ATTACHED IMAGE IS THE OVERVIEW PANEL OF THE APPROVED LOCATION, AND IT IS THE "
    "ORIENTATION REFERENCE FOR THE WHOLE SET.\n"
    "It shows the complete location from above. Use it to place the architecture and every fixed "
    "object of THIS location in the output panels: same room proportions and axis, same door and "
    "opening positions on the same walls, same rows and counts of furniture, same floor markings in "
    "the same zones. Object identities, counts, shapes, proportions, materials and colours must "
    "match it. Do NOT copy its camera, framing, lighting or haze: the output panels are rendered "
    "from the panel text, the appearance text and the STYLE block below. Do NOT turn the output into "
    "a sheet of this reference or add its borders, captions or text. Every reference object inside "
    "the specified view and not physically occluded must stay visible and in its place."
)

SHEET_REFERENCE_INSTRUCTION = (
    "CRITICAL: THE ATTACHED APPROVED LOCATION SHEET IS THE GEOMETRY AND APPEARANCE REFERENCE.\n"
    "ATTACHED IMAGE 1 IS THE APPROVED 2x2 LOCATION REFERENCE SHEET: four accepted camera panels of "
    "ONE physical location, not four different places. Treat all four of its panels as the SAME "
    "fixed set: keep architecture, object identities, counts, shapes, proportions, materials, "
    "colours and fixed positions identical in every output panel. A panel may show only what its "
    "camera sees; genuine occlusion hides visibility, never objects — every reference object that "
    "is inside the specified view and not physically occluded must remain, even if unnamed. "
    "Do NOT add, move, mirror, replace, reshape or redesign objects, and do not change the cameras "
    "specified below. Do NOT copy the reference sheet's grid, panel borders or captions into the "
    "output image: the output panels, their cameras and states come from the panel text, the "
    "appearance text and the STYLE block below. The attached sheet fixes the SET and its accepted "
    "appearance; the written text controls HOW the requested panels are framed and rendered."
)

def single_view_prompt(
    project: Any, attrs: dict[str, Any], view_id: str, *, require_reference_ready: bool = True,
) -> dict[str, Any]:
    from app.services.plan_cinema import locations_render as locations
    from app.services.plan_cinema.backgrounds_render import _style_block, project_style
    from app.services.plan_cinema.render_appearance import background_appearance_block

    matches = [v for v in attrs.get("виды", []) if v.get("id") == view_id]
    if len(matches) != 1 or not str(matches[0].get("промт") or "").strip():
        raise ValueError(f"Нет единственного принятого вида {view_id}")
    # The selected card contract (not the legacy top-down one) decides which published
    # reference is valid for this location.
    reference = reference_info(project, attrs, spec=locations.location_spec(project, attrs))
    if require_reference_ready and not reference.get("ready"):
        raise ValueError("Нужен уже готовый образец локации; новый не генерирую")
    panel: dict[str, Any] = {}
    if reference.get("layout") == "2x2":
        from app.services.plan_cinema.image_prompt_refs_v2 import location_panel_reference

        # A location sheet covers four accepted views: single-view generation may only
        # see its own audited panel, never the whole sheet (that would mix cameras).
        panel_path, panel = location_panel_reference(project, reference, view_id)
        reference = {**reference, "path": str(panel_path), "instruction": PANEL_REFERENCE_INSTRUCTION,
                     "panel": panel}
        instruction = PANEL_REFERENCE_INSTRUCTION
    else:
        instruction = reference.get("instruction") or REFERENCE_INSTRUCTION
        for old, new in (
            ("the four specified camera views below", "the single specified camera view below"),
            ("inside a panel", "in the image"),
            ("accepted panel descriptions", "accepted view description"),
            ("across all four panels", "across views of this location"),
            ("written panel descriptions", "written view description"),
        ):
            instruction = instruction.replace(old, new)
    style, style_text, _ = project_style(project)
    block = _style_block(style_text) if style_text else ""
    view_prompt = matches[0]["промт"]
    prompt = (
        "Generate ONE full-frame image of ONE camera view, not a grid, collage, contact sheet "
        "or multi-panel image. No people, human shadows or reflections; no added captions or "
        "borders. Preserve required physical inscriptions.\n\n" + instruction
        + "\n\n" + background_appearance_block(attrs)
        + "\n\nACCEPTED SINGLE CAMERA VIEW:\n" + view_prompt
        + ("\n\n" + block if block else "")
    )
    return {"prompt": prompt, "view_prompt": view_prompt, "style": style,
            "layout_reference": reference, "view_id": view_id, "panel": panel,
            "location_code": reference["location_code"], "preserve_prompt": True}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def reference_spec(
    project: Any, attrs: dict[str, Any], *, media_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from app.services.plan_cinema.backgrounds_render import _background_media_settings

    parent = str(attrs.get("location_code") or attrs.get("id") or "")
    if not re.fullmatch(r"f\d+", parent):
        raise ValueError("Нет корректного кода физической локации для образца сверху")
    artifact = Path(project.data_dir) / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json"
    payload = json.loads(artifact.read_text(encoding="utf-8"))
    rows = [r for r in payload.get("локации", []) if r.get("фон") == parent]
    if len(rows) != 1:
        raise ValueError(f"{parent}: нет единственного принятого паспорта")
    row = rows[0]
    if row.get("location_id") != attrs.get("location_id") or row.get("source_key") != attrs.get("source_key"):
        raise ValueError(f"{parent}: паспорт и принятые виды относятся к разным исходникам")
    passport = row["паспорт"]
    if passport.get("id") != row["location_id"]:
        raise ValueError(f"{parent}: неверный id паспорта")
    media = dict(media_settings) if media_settings is not None else _background_media_settings(project)
    card = row["result"]["локация"]["промт"]
    spec = {"version": 2, "reference_contract": UNTEXTURED_REFERENCE_CONTRACT,
            "location_code": parent, "location_id": row["location_id"],
            "passport": passport, "canonical_en_card": card, "style": "",
            "style_block": "", "media": media}
    prompt = (
        "Generate ONE canonical full-location TOP-DOWN REFERENCE SAMPLE image, not a grid. "
        "STRICT UNTEXTURED TECHNICAL GEOMETRY PROXY — NEUTRAL MATTE CLAY ONLY. "
        "Camera strictly vertically overhead, orthographic plan projection, no isometric or "
        "oblique perspective, north/the top of the supplied plan at image top. Show the entire "
        "location at one consistent scale. For interiors remove ONLY roof/ceiling for visibility; "
        "retain wall thickness, partitions, doors, windows, fixed fixtures and EVERY furniture item. "
        "For exteriors show the entire described platform/courtyard and its fixed boundaries. "
        "Preserve all object identities, counts, silhouettes, shapes, proportions, dimensions, "
        "orientations, positions and spatial relationships. Keep separate objects separate. "
        "Do not omit, merge, duplicate, reshape or simplify a furnishing group into generic clutter. "
        "Where the passport gives only a region rather than an exact coordinate, choose ONE plausible "
        "arrangement within that region and keep it fixed; do not contradict any stated position or quantity. "
        "This fills an unspecified position geometrically; it does not alter the accepted passport. "
        "No invented rooms, furnishings, props, decorations or geometry. No people, human shadows or reflections. "
        "Omit only individually handled story props explicitly excluded by the canonical empty-set text; "
        "retain ordinary stock, mail and permanent equipment. Show an empty set, not action.\n\n"
        "MANDATORY APPEARANCE OVERRIDE FOR THIS TECHNICAL PROXY:\n"
        "Render EVERY surface with one uniform neutral light-grey matte clay material, untextured and "
        "unpainted. Surface colours, material names, surface finishes, age, wear, dirt, texture, time of day "
        "and lighting mentioned in the source below identify the real set but MUST NOT be depicted here. "
        "Do not render wood grain, fabric weave, plaster texture, brick/stone texture, metal shine, rust, "
        "paper printing, scratches, weathering, photographic detail or cinematic colour grading. "
        "Retain geometry-bearing edges, structural joints, openings, floorboard dimensions, curtain folds "
        "and distinct object shapes; do not replace them with texture or erase them. "
        "Use only neutral even technical illumination and minimal soft contact shading to make shapes readable. "
        "No dramatic shadows, atmosphere, glow, reflected colour or inherited narrative lighting. "
        "No legible letters, logos, captions, diagrams, compass labels or printed dimensions: retain the "
        "geometry and placement of physical sign boards, not their surface lettering. "
        "This is deliberately NOT a photorealistic finished scene; it supplies geometry only for later "
        "views whose materials and lighting will be generated independently from text.\n\n"
        "ORIGINAL ACCEPTED LOCATION PASSPORT — GEOMETRY / OBJECT IDENTITY SOURCE ONLY; "
        "IGNORE ITS APPEARANCE AND LIGHTING INSTRUCTIONS:\n"
        + _json(passport) + "\n\nCANONICAL OBJECT NAMES / EMPTY-SET CONTENTS — "
        "GEOMETRY AND EXCLUSIONS ONLY, NOT MATERIAL OR LIGHT REFERENCE:\n" + card
        + "\n\nFINAL OUTPUT CHECK: one complete overhead geometry proxy, ALL surfaces uniform neutral "
        "light-grey matte clay; no textures, real material colours, photographic finishes or narrative lighting. "
        "Preserve every accepted object and all geometry; the source appearance above is not a rendering instruction."
    )
    spec["topdown_prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    key = hashlib.sha256(_json(spec).encode()).hexdigest()
    root = Path(project.data_dir) / "backgrounds/topdown"
    return {**spec, "key": key, "source_key": row["source_key"], "prompt": prompt,
            "passport_sha256": hashlib.sha256(_json(passport).encode()).hexdigest(),
            "path": root / f"{parent}-{key[:16]}.png",
            "manifest": root / f"{parent}-{key[:16]}.json"}


def verified_manifest(
    spec: dict[str, Any], manifest: Path, *, allow_stale: bool = False,
) -> dict[str, Any]:
    """Verify asset integrity; old prompt contracts are display-only, never ready."""
    from PIL import Image

    root = Path(spec["manifest"]).parent.resolve()
    manifest = Path(manifest).resolve()
    if manifest.parent != root or not manifest.is_file():
        raise ValueError(f"{spec['location_code']}: неверный путь манифеста образца")
    record = json.loads(manifest.read_text(encoding="utf-8"))
    key = str(record.get("key") or "")
    if not re.fullmatch(r"[a-f0-9]{64}", key) or manifest.stem != f"{spec['location_code']}-{key[:16]}":
        raise ValueError(f"{spec['location_code']}: неверная идентичность образца")
    identity = ("location_code", "location_id", "passport_sha256", "canonical_en_card")
    if any(record.get(field) != spec.get(field) for field in identity):
        raise ValueError(f"{spec['location_code']}: паспорт опубликованного образца устарел")
    if record.get("owner_node_type") == "locations" and record.get("source_key") != spec.get("source_key"):
        raise ValueError(f"{spec['location_code']}: исходная ревизия опубликованной локации устарела")
    actual_prompt = record.get("prompt")
    if not isinstance(actual_prompt, str) or hashlib.sha256(actual_prompt.encode()).hexdigest() != record.get("topdown_prompt_sha256"):
        raise ValueError(f"{spec['location_code']}: сохранённый промпт образца изменён или отсутствует")
    path = manifest.with_suffix(".png")
    if path.resolve().parent != root or not path.is_file():
        raise ValueError(f"{spec['location_code']}: неполный образец сверху, генерация листа запрещена")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if record.get("image_sha256") != sha:
        raise ValueError(f"{spec['location_code']}: образец сверху изменён или устарел")
    with Image.open(path) as image:
        image.verify()
    current = (record.get("reference_contract") in READY_REFERENCE_CONTRACTS
               and record.get("version") == 2
               and record.get("topdown_prompt_sha256") == spec["topdown_prompt_sha256"]
               and record.get("style_block") == "" and record.get("style") == "")
    if not current and not allow_stale:
        raise ValueError(f"{spec['location_code']}: образец устарел; нужен актуальный образец локации")
    sheet = record.get("reference_contract") == SHEET_REFERENCE_CONTRACT
    return {"ready": current, "stale": not current, "location_code": spec["location_code"], "key": key,
            "path": str(path), "sha256": sha, "passport_sha256": spec["passport_sha256"],
            "source_key": spec["source_key"], "manifest": str(manifest),
            "media_settings": record.get("media") or {}, "dimensions": record.get("dimensions"),
            "prompt": actual_prompt, "style": record.get("style") or "",
            "reference_contract": record.get("reference_contract"),
            "layout": record.get("layout") or record.get("location_image_layout"),
            "sheet_code": record.get("sheet_code"),
            "sheet_panels": record.get("sheet_panels") or [],
            "prompt_chars": record.get("prompt_chars"), "trimmed": bool(record.get("trimmed")),
            "prompt_trim": record.get("prompt_trim") or {},
            "reason": "" if current else "Сохранённый образец снят с генерации: другой промпт или контракт",
            "instruction": SHEET_REFERENCE_INSTRUCTION if sheet else REFERENCE_INSTRUCTION}


def _published_reference(project: Any, spec: dict[str, Any]) -> dict[str, Any] | None:
    meta = getattr(project, "meta", None) or {}
    published = meta.get("published_location_references") if isinstance(meta, dict) else None
    selected = published.get(spec["location_code"]) if isinstance(published, dict) else None
    if selected is None:
        return None
    if not isinstance(selected, dict) or not isinstance(selected.get("manifest"), str):
        raise ValueError(f"{spec['location_code']}: неверная публикация образца локации")
    manifest = Path(selected["manifest"])
    record = json.loads(manifest.read_text(encoding="utf-8"))
    same_code = record.get("location_code") == spec.get("location_code")
    same_location = record.get("location_id") == spec.get("location_id")
    same_key = record.get("source_key") == spec.get("source_key")
    # The aggregate ``source_key`` follows the CAMERA plan revision, while the published
    # top-down sample is a projection of the LOCATION PASSPORT. Live run 2026-11-29: after
    # the camera plan was rewritten, all 11 samples still pointed at the SAME passport
    # (``passport_sha256`` equal), yet the key check refused them and every background was
    # rendered without a geometry anchor — invented rooms, moved doors, "geometry broken
    # in every background". A matching passport proves the set is the same, so the sample
    # stays a valid geometry reference; only a different passport is a real mismatch.
    same_passport = bool(record.get("passport_sha256")) and record.get("passport_sha256") == spec.get("passport_sha256")
    if not (same_code and same_location and (same_key or same_passport)):
        raise ValueError(f"{spec['location_code']}: паспорт и выбранная локация относятся к разным исходникам")
    # A published 2x2 sheet must never be passed off as the top-down geometry proxy
    # (and vice versa): the contract of the current prompt decides which one is valid.
    expected_contract = spec.get("reference_contract") or UNTEXTURED_REFERENCE_CONTRACT
    record_contract = record.get("reference_contract")
    if record_contract not in (None, expected_contract):
        if SHEET_REFERENCE_CONTRACT in (record_contract, expected_contract):
            raise ValueError(
                f"{spec['location_code']}: опубликованный образец ({record_contract}) "
                f"не соответствует текущему промпту ({expected_contract}); нужен новый образец"
            )
    current = (record_contract in (None, expected_contract)
               and record.get("version") == 2
               and record.get("topdown_prompt_sha256") == spec.get("topdown_prompt_sha256")
               and record.get("style") == "" and record.get("style_block") == "")
    path = Path(selected.get("path") or record.get("image_path") or manifest.with_suffix(".png"))
    exists = path.is_file()
    actual_prompt = record.get("prompt")
    if not isinstance(actual_prompt, str) or hashlib.sha256(actual_prompt.encode()).hexdigest() != record.get("topdown_prompt_sha256"):
        raise ValueError(f"{spec['location_code']}: сохранённый промпт опубликованного образца изменён")
    if not exists or not record.get("image_sha256") or hashlib.sha256(path.read_bytes()).hexdigest() != record.get("image_sha256"):
        raise ValueError(f"{spec['location_code']}: PNG опубликованного образца изменён или отсутствует")
    from PIL import Image
    try:
        with Image.open(path) as image:
            image.verify()
    except Exception as exc:
        raise ValueError(f"{spec['location_code']}: PNG опубликованного образца повреждён") from exc
    sheet = record_contract == SHEET_REFERENCE_CONTRACT
    # The sample is usable as a geometry anchor when it was made from the SAME passport
    # with the SAME blueprint format (version 2 + matching contract), even if the camera
    # plan revision (and therefore the aggregate source_key / prompt sha) moved on: the
    # set itself did not change, so refusing it only costs geometry.
    geometry_ok = (exists and same_passport
                   and record.get("version") == 2
                   and record_contract in (None, expected_contract))
    return {"ready": exists and (current or geometry_ok), "stale": exists and not current,
            "geometry_ok": geometry_ok, "current": current,
            "location_code": spec["location_code"],
            "key": selected.get("key") or record.get("key"), "path": str(path), "manifest": str(manifest),
            "sha256": record.get("image_sha256") or selected.get("sha256") or "",
            "passport_sha256": record.get("passport_sha256") or selected.get("passport_sha256") or "",
            "source_key": record["source_key"], "media_settings": record.get("media") or selected.get("media_settings") or {},
            "dimensions": record.get("dimensions"), "prompt": record.get("prompt") or "", "style": record.get("style") or "",
            "reference_contract": record_contract,
            "instruction": SHEET_REFERENCE_INSTRUCTION if sheet else REFERENCE_INSTRUCTION,
            "layout": record.get("layout") or record.get("location_image_layout"),
            "sheet_code": record.get("sheet_code"),
            "sheet_panels": record.get("sheet_panels") or [],
            "prompt_chars": record.get("prompt_chars"), "trimmed": bool(record.get("trimmed")),
            "prompt_trim": record.get("prompt_trim") or {},
            "reason": ("" if exists and current else
                       ("Выбранный файл локации отсутствует" if not exists
                        else "Опубликованный образец снят с генерации: другой промпт или контракт"))}



def _compatible_manifests(spec: dict[str, Any], *, current_only: bool) -> list[Path]:
    identity = ("location_code", "location_id", "passport_sha256", "canonical_en_card")
    expected_contract = spec.get("reference_contract") or UNTEXTURED_REFERENCE_CONTRACT
    matches = []
    for candidate in spec["manifest"].parent.glob(f"{spec['location_code']}-*.json"):
        if candidate.name.endswith((".attempt.json", ".png.json")):
            continue
        saved = json.loads(candidate.read_text(encoding="utf-8"))
        if any(saved.get(field) != spec.get(field) for field in identity):
            continue
        if current_only and (saved.get("reference_contract") != expected_contract
                             or saved.get("topdown_prompt_sha256") != spec["topdown_prompt_sha256"]):
            continue
        matches.append(candidate)
    return matches


def display_reference_info(
    project: Any, attrs: dict[str, Any], *, spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read-only history fallback: a verified old PNG is visible but marked stale."""
    spec = spec if spec is not None else _location_card_spec(project, attrs)
    published = _published_reference(project, spec)
    if published is not None:
        return published
    if spec["path"].exists() or spec["manifest"].exists():
        return verified_manifest(spec, spec["manifest"], allow_stale=True)
    matches = _compatible_manifests(spec, current_only=False)
    if len(matches) > 1:
        raise ValueError(f"{spec['location_code']}: несколько образцов одной локации, нужен явный выбор")
    if matches:
        return verified_manifest(spec, matches[0], allow_stale=True)
    return {"ready": False, "stale": False, "location_code": spec["location_code"], "key": spec["key"]}


def _location_card_spec(project: Any, attrs: dict[str, Any]) -> dict[str, Any]:
    from app.services.plan_cinema import locations_render as locations
    from app.services.plan_cinema.location_card_actions import apply_card_overlay

    # The selected location-card prompt decides the contract; the legacy top-down spec
    # alone cannot tell an approved 2x2 sheet apart from a geometry proxy. The card
    # overlay (project overrides, local cards) is part of that selected prompt, so a
    # caller may pass bare accepted attrs and still get the same contract as the node.
    reference_code = str(attrs.get("location_reference_code") or "").strip()
    code = reference_code or str(attrs.get("location_code") or attrs.get("id") or "")
    snapshot = attrs.get("location_reference_attrs")
    if reference_code and not isinstance(snapshot, dict):
        raise ValueError("Нет исходного контракта референса частичной локации")
    overlaid = {**snapshot, "location_code": code, "id": code} if reference_code else attrs
    if code:
        overlaid = apply_card_overlay(project, {code: {**overlaid, "id": code, "location_code": code}}).get(code, overlaid)
        # A caller that already carries the card overlay (loaded cards, tests) must win:
        # re-applying an empty project map would silently drop the selected sheet prompt.
        if attrs.get("_location_override"):
            overlaid = {**overlaid, "_location_override": attrs["_location_override"]}
    return locations.location_spec(project, overlaid)


def reference_info(
    project: Any, attrs: dict[str, Any], *, spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from app.services.plan_cinema.reference_declaration import declared_reference

    # ``spec`` is the selected location-card contract when the caller has it: only that
    # tells a top-down geometry proxy apart from an approved 2x2 views sheet.
    spec = spec if spec is not None else _location_card_spec(project, attrs)
    published = _published_reference(project, spec)
    if published is not None:
        return declared_reference(published)
    # Legacy unpublished files retain their historical lookup behavior.
    if spec["path"].exists() or spec["manifest"].exists():
        return declared_reference(verified_manifest(spec, spec["manifest"]))
    matches = _compatible_manifests(spec, current_only=True)
    if len(matches) > 1:
        raise ValueError(f"{spec['location_code']}: несколько образцов одной локации, нужен явный выбор")
    if matches:
        return declared_reference(verified_manifest(spec, matches[0]))
    return declared_reference(display_reference_info(project, attrs, spec=spec))


async def ensure_reference(
    session: Any, project: Any, attrs: dict[str, Any], *, retry_run: str | None = None,
) -> dict[str, Any]:
    from PIL import Image

    from app.services.outsee_retry import generate_image_with_retries
    from app.services.plan_cinema.location_artifacts import record_location_artifact

    spec = reference_spec(project, attrs)
    lock = _LOCKS.setdefault(str(spec["path"].parent / spec["location_code"]), asyncio.Lock())
    async with lock:
        info = reference_info(project, attrs)
        if info["ready"]:
            return info
        previous_attempt = False
        for previous_claim in spec["path"].parent.glob(f"{spec['location_code']}-*.attempt.json"):
            claim_data = json.loads(previous_claim.read_text(encoding="utf-8"))
            if claim_data.get("prompt_sha256") == spec["topdown_prompt_sha256"]:
                previous_attempt = True
                if retry_run and claim_data.get("manual_run") == retry_run:
                    raise ValueError(
                        f"{spec['location_code']}: попытка этого ручного запуска уже использована; автоповтор запрещён"
                    )
        if previous_attempt and not retry_run:
            raise ValueError(
                f"{spec['location_code']}: предыдущая попытка образца не завершилась; "
                "новое ручное ▶ ноды разрешает одну повторную попытку, автоповтор запрещён"
            )
        if retry_run and not re.fullmatch(r"[a-f0-9]{32}", retry_run):
            raise ValueError("Некорректный идентификатор ручного запуска фонов")
        path = spec["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".png.part")
        if temporary.exists():
            raise ValueError(f"{spec['location_code']}: незавершённый образец, не отправляю дубликат")
        media = spec["media"]
        claim = (path.with_suffix(f".retry-{retry_run}.attempt.json") if retry_run
                 else path.with_suffix(".attempt.json"))
        if claim.exists():
            raise ValueError(f"{spec['location_code']}: попытка этого ручного запуска уже использована; автоповтор запрещён")
        with claim.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps({"key": spec["key"], "prompt_sha256": spec["topdown_prompt_sha256"],
                                     "manual_run": retry_run, "status": "submitted_once_do_not_automatically_retry"}))
        try:
            await generate_image_with_retries(None, None, prompt=spec["prompt"], out_path=temporary,
                max_attempts_per_prompt=1, gpt_rewrite=False, preserve_prompt=True,
                model_slug=media["model_slug"], aspect_ratio=media["aspect_slug"],
                resolution=media["resolution_slug"], quality=media["quality_slug"], project_id=project.id)
            with Image.open(temporary) as image:
                image.load()
                dimensions = list(image.size)
            temporary.replace(path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        record = {k: v for k, v in spec.items() if k not in {"path", "manifest"}}
        record.update(image_path=str(path), dimensions=dimensions,
                      image_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                      purpose="canonical_location_topdown_sample", approval="generated_sample_not_human_approved")
        temporary_manifest = spec["manifest"].with_suffix(".json.part")
        temporary_manifest.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary_manifest.replace(spec["manifest"])
        await record_location_artifact(session, project, code=spec["location_code"] + "-topdown", path=path,
            extra={"purpose": record["purpose"], "location_code": spec["location_code"],
                   "reference_key": spec["key"], "passport_sha256": spec["passport_sha256"],
                   "image_sha256": record["image_sha256"], "prompt": spec["prompt"], "style": spec["style"]})
        return reference_info(project, attrs)
