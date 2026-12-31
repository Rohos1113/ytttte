"""Fail-closed references for accepted image prompts, without legacy guesses."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from app.models import Artifact, ArtifactKind, Entity, Frame


class ImagePromptV2Error(ValueError):
    """A v2 shot must not fall back to its legacy prompt or references."""


@dataclass(frozen=True)
class ResolvedPrompt:
    prompt: str
    refs: list[Path]
    fingerprint: str
    source_fingerprint: str


def _ready_payload(card: dict[str, Any]) -> dict[str, Any]:
    payload = card.get("image_prompt")
    if not isinstance(payload, dict) or payload.get("version") != 2:
        raise ImagePromptV2Error("invalid image_prompt contract")
    status = payload.get("status")
    if status != "ready":
        reasons = payload.get("reasons")
        detail = "; ".join(str(reason) for reason in reasons) if isinstance(reasons, list) else ""
        raise ImagePromptV2Error(f"image_prompt {status or 'invalid_status'}: {detail}")
    if payload.get("reasons") != []:
        raise ImagePromptV2Error("ready image_prompt has unresolved reasons")
    if not isinstance(payload.get("source_fingerprint"), str) or not payload["source_fingerprint"]:
        raise ImagePromptV2Error("missing source_fingerprint")
    return payload


async def _current_sources(session: Any, project: Any) -> tuple[list[Any], dict, dict]:
    from sqlalchemy import select

    from app.services.plan_cinema import apply

    # Refresh identity-mapped objects before the standard, compiler-compatible loaders.
    for model in (Frame, Entity):
        (await session.execute(
            select(model).where(model.project_id == project.id)
            .execution_options(populate_existing=True)
        )).scalars().all()
    return (
        await apply.load_scenes(session, project),
        await apply.load_characters(session, project),
        await apply.load_backgrounds(session, project),
    )


async def _background_artifacts(session: Any, project: Any) -> list[Any]:
    from sqlalchemy import select

    return list((await session.execute(
        select(Artifact).where(
            Artifact.project_id == project.id,
            Artifact.kind == ArtifactKind.background_reference,
        ).execution_options(populate_existing=True)
    )).scalars().all())


def _required_file(base: Path, folder: str, code: Any, pattern: str) -> Path:
    if not isinstance(code, str) or not re.fullmatch(pattern, code):
        raise ImagePromptV2Error(f"invalid {folder} reference code: {code!r}")
    path = base / folder / f"{code}.png"
    if not path.is_file() or path.stat().st_size <= 32:
        raise ImagePromptV2Error(f"missing {folder} reference: {code}")
    if not path.resolve().is_relative_to((base / folder).resolve()):
        raise ImagePromptV2Error(f"reference outside project: {code}")
    from PIL import Image

    try:
        with Image.open(path) as image:
            image.verify()
    except (OSError, ValueError) as exc:
        raise ImagePromptV2Error(f"invalid {folder} reference file: {code}") from exc
    return path


def crop_sheet_panel(
    image_path: Path, *, panel: int, position: str, cache_dir: Path, cache_material: str,
) -> Path:
    """Crop one audited panel out of a 2x2 sheet and cache the exact crop.

    Panels are addressed by their audited number/position, never by sniffing image
    content. A sheet whose panels disagree with their positions is rejected: the crop
    is a paid generation reference, so a wrong quadrant would silently ruin the frame.
    """
    from PIL import Image

    from app.services.plan_cinema.background_sheets import POSITIONS

    if type(panel) is not int or not 1 <= panel <= 4:
        raise ImagePromptV2Error(f"invalid sheet panel: {panel!r}")
    if position not in POSITIONS:
        raise ImagePromptV2Error(f"invalid sheet panel position: {position!r}")
    if POSITIONS[panel - 1] != position:
        raise ImagePromptV2Error(f"sheet panel {panel} is {POSITIONS[panel - 1]}, not {position}")
    raw = image_path.read_bytes()
    # Include geometry even when a caller's material does not. Hash current bytes,
    # not mtime/size: replacing a sheet in place must invalidate every old crop.
    material = json.dumps(["panel-crop-v1", hashlib.sha256(raw).hexdigest(),
                           panel, position, cache_material], ensure_ascii=False).encode()
    cache_key = hashlib.sha256(material).hexdigest()
    target = cache_dir / f"{cache_key}.png"
    checksum = cache_dir / f"{cache_key}.sha256"
    try:
        cached = target.read_bytes()
        if checksum.read_text(encoding="ascii") == f"{cache_key}:{hashlib.sha256(cached).hexdigest()}":
            return target
    except (OSError, UnicodeError):
        pass
    # Existing PNGs without our matching checksum are untrusted, including legacy
    # entries and interrupted/corrupt writes. Rebuild before publishing a checksum.
    crop_bytes = b""
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            width, height = image.size
            if width >= 2 and height >= 2:
                mid_x, mid_y = width // 2, height // 2
                column, row = (panel - 1) % 2, (panel - 1) // 2
                left, right = (0, mid_x) if column == 0 else (mid_x, width)
                top, bottom = (0, mid_y) if row == 0 else (mid_y, height)
                cropped = image.crop((left, top, right, bottom))
                buffer = io.BytesIO()
                cropped.save(buffer, format="PNG")
                crop_bytes = buffer.getvalue()
    except (OSError, ValueError) as exc:
        raise ImagePromptV2Error(f"invalid sheet image: {image_path.name}") from exc
    if not crop_bytes:
        raise ImagePromptV2Error("sheet is too small for four panels")
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = cache_dir / f"{cache_key}-{uuid.uuid4().hex}.part"
    checksum_tmp = tmp.with_suffix(".sha256.part")
    try:
        tmp.write_bytes(crop_bytes)
        checksum_tmp.write_text(f"{cache_key}:{hashlib.sha256(crop_bytes).hexdigest()}", encoding="ascii")
        os.replace(tmp, target)
        os.replace(checksum_tmp, checksum)
    finally:
        tmp.unlink(missing_ok=True)
        checksum_tmp.unlink(missing_ok=True)
    return target


def location_panel_reference(
    project: Any, reference: dict[str, Any], view_id: str,
) -> tuple[Path, dict[str, Any]]:
    """Panel of a location's 2x2 sheet that belongs to one accepted view.

    Fail-closed: an unaudited image, a padding panel or a view outside the sheet is an
    error, never a silent whole-sheet reference (that would put four cameras into one
    paid generation).
    """
    code = str(reference.get("location_code") or reference.get("sheet_code") or "")
    if not isinstance(reference, dict) or reference.get("layout") != "2x2":
        raise ImagePromptV2Error(f"location {code or 'unknown'}: accepted image is not an audited 2x2 sheet")
    panels = reference.get("sheet_panels")
    if not isinstance(panels, list) or len(panels) != 4:
        raise ImagePromptV2Error(f"location {code}: 2x2 sheet has no panel audit")
    matching = [row for row in panels if isinstance(row, dict) and row.get("view_id") == view_id]
    if len(matching) != 1:
        raise ImagePromptV2Error(f"location {code}: sheet has no single panel for view {view_id}")
    panel = matching[0]
    if panel.get("repeated_padding"):
        raise ImagePromptV2Error(f"location {code}: view {view_id} is sheet padding, its panel is a duplicate")
    path = Path(str(reference.get("path") or ""))
    if not path.is_file() or path.stat().st_size <= 32:
        raise ImagePromptV2Error(f"location {code}: sheet file is missing")
    base = Path(project.data_dir)
    if not path.resolve().is_relative_to((base / "backgrounds").resolve()):
        raise ImagePromptV2Error(f"location {code}: sheet is outside the project")
    material = json.dumps({
        "sheet_code": reference.get("sheet_code"), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "panel": panel.get("panel"), "position": panel.get("position"), "view_id": view_id,
    }, sort_keys=True)
    target = crop_sheet_panel(Path(path), panel=int(panel["panel"]), position=str(panel["position"]),
                              cache_dir=base / ".cache" / "image_prompt_v2", cache_material=material)
    return target, panel


def _sheet_reference(
    project: Any,
    binding: Any,
    backgrounds: dict,
    artifacts: list[Any],
    scenes: Any = None,
) -> Path:
    from app.services.plan_cinema import backgrounds_render
    from app.services.plan_cinema.background_sheets import POSITIONS

    if not isinstance(binding, dict):
        raise ImagePromptV2Error("missing background binding")
    required = ("background_code", "location_id", "source_key", "view_id", "sheet_code", "panel", "position")
    if any(key not in binding or binding[key] in (None, "") for key in required):
        raise ImagePromptV2Error("incomplete background binding")
    code = binding["background_code"]
    attrs = backgrounds.get(code)
    if not isinstance(attrs, dict) or attrs.get("background_plan_version") != 2:
        raise ImagePromptV2Error(f"missing current v2 background: {code}")
    if any(binding[key] != attrs.get(key) for key in ("location_id", "source_key")):
        raise ImagePromptV2Error(f"stale background source_key/location_id: {code}")
    views = attrs.get("виды")
    if not isinstance(views, list) or not views or any(not isinstance(v, dict) for v in views):
        raise ImagePromptV2Error(f"missing accepted background views: {code}")
    ids = [view.get("id") for view in views]
    if any(not isinstance(view_id, str) or not view_id for view_id in ids) or len(ids) != len(set(ids)):
        raise ImagePromptV2Error(f"invalid accepted background view ids: {code}")
    if binding["view_id"] not in ids:
        raise ImagePromptV2Error(f"missing accepted background view: {binding['view_id']}")
    index = ids.index(binding["view_id"])
    expected_sheet = code if index // 4 == 0 else f"{code}-s{index // 4 + 1:02d}"
    panel = index % 4 + 1
    if (type(binding["panel"]) is not int or binding["panel"] != panel
            or binding["position"] != POSITIONS[panel - 1]
            or binding["sheet_code"] != expected_sheet):
        raise ImagePromptV2Error("background sheet/panel/position mismatch (padding is not selectable)")
    try:
        # Панель листа обязана собираться так же, как её собирает рендер фона:
        # с камерой шота. Без контекста текст панели берёт камеру вида из плана,
        # и отпечаток нарисованного листа перестаёт сходиться.
        from app.services.plan_cinema.background_sheets import expand_sheets

        context = backgrounds_render.view_context_from_scenes(scenes, backgrounds)
        sheets = expand_sheets({code: attrs}, view_context=context or None)
        sheet_attrs = sheets[expected_sheet]
    except (ValueError, KeyError) as exc:
        raise ImagePromptV2Error(f"invalid current background sheet: {code}: {exc}") from exc
    mapping = sheet_attrs["sheet_panels"]
    matching = [art for art in artifacts if (art.meta or {}).get("background") == expected_sheet]
    if len(matching) != 1:
        raise ImagePromptV2Error(f"missing or ambiguous background_reference artifact: {expected_sheet}")
    artifact = matching[0]
    meta = artifact.meta or {}
    if (meta.get("source_key") != binding["source_key"]
            or meta.get("location_code") != code
            or meta.get("sheet_number") != index // 4 + 1
            or meta.get("sheet_panels") != mapping
            or (meta.get("location_id") is not None and meta["location_id"] != binding["location_id"])):
        raise ImagePromptV2Error(f"stale background artifact source/sheet_panels: {expected_sheet}")
    selected = mapping[panel - 1]
    if selected.get("repeated_padding") or any(selected[key] != binding[key] for key in ("view_id", "panel", "position")):
        raise ImagePromptV2Error("background panel is padding or does not match the selected view")
    info = backgrounds_render.build_background_prompt(project, sheet_attrs)
    media = backgrounds_render._background_media_settings(project)
    fingerprint = backgrounds_render.prompt_fingerprint(
        info["prompt"], info.get("style") or "", info.get("layout_reference"), media,
    )
    if meta.get("fingerprint") != fingerprint or meta.get("prompt") != info["prompt"]:
        raise ImagePromptV2Error(f"stale background prompt hash: {expected_sheet}")
    if info.get("reference_required") and not (info.get("layout_reference") or {}).get("ready"):
        raise ImagePromptV2Error(f"missing current location reference: {code}")
    expected_path = backgrounds_render.background_path(project, expected_sheet)
    path = Path(artifact.path or "")
    if path.resolve() != expected_path.resolve() or not path.is_file() or path.stat().st_size <= 32:
        raise ImagePromptV2Error(f"missing or wrong background sheet file: {expected_sheet}")
    if not path.resolve().is_relative_to((Path(project.data_dir) / "backgrounds").resolve()):
        raise ImagePromptV2Error("background sheet outside project")
    if meta.get("mtime") is None or meta["mtime"] != int(path.stat().st_mtime):
        raise ImagePromptV2Error(f"stale background sheet file mtime: {expected_sheet}")
    # One shared crop path for background sheets and location sheets: the same file
    # must always yield the same panel for the same binding, cached byte-for-byte.
    return crop_sheet_panel(
        path, panel=panel, position=binding["position"],
        cache_dir=Path(project.data_dir) / ".cache" / "image_prompt_v2",
        cache_material=fingerprint + json.dumps(binding, sort_keys=True),
    )


def validate_reference_transport(project: Any, refs: list[Path], *, model_slug: str | None = None) -> None:
    """Reject local adapter limits before it can silently discard references."""
    from app.services.media_route import image_provider_for
    from app.settings import settings

    slug = model_slug or getattr(settings, "outsee_default_image_model", None)
    backend = image_provider_for(slug)
    limit: int | None = None
    if backend == "outsee":
        limit = 9  # outsee_http._normalize_refs currently slices to nine.
    elif backend == "minimax":
        limit = 1
    elif backend == "kie":
        from app.bots.kie_http import IMAGE_GENERATOR_TO_KIE_ID
        from app.services import kie_catalog

        key = IMAGE_GENERATOR_TO_KIE_ID.get(str(slug)) or str(slug or "").replace("_", "-")
        spec = kie_catalog.get_model(key)
        if not spec:
            raise ImagePromptV2Error(f"cannot verify reference transport for KIE model {key}")
        fields = {f["name"]: f for f in spec.get("fields") or []}
        field = next((fields[name] for name in ("image_urls", "image_url", "imageUrls") if name in fields), None)
        if field is None:
            limit = 0
        elif field["name"] == "image_url":
            limit = 1
        else:
            limit = field.get("max_items")
    elif backend != "pay52":
        raise ImagePromptV2Error(f"unverified reference transport: {backend}")
    if limit is not None and len(refs) > int(limit):
        raise ImagePromptV2Error(f"reference transport limit: {backend} accepts {limit}, required {len(refs)}; no references dropped")


def _direct_location_file(project: Any, location: Any) -> Path:
    if not isinstance(location, dict) or location.get("ready") is not True:
        raise ImagePromptV2Error("direct location reference is not ready")
    path = Path(str(location.get("path") or ""))
    base = Path(project.data_dir) / "backgrounds"
    if not path.resolve().is_relative_to(base.resolve()) or not path.is_file() or path.stat().st_size <= 32:
        raise ImagePromptV2Error("direct location reference missing or outside project")
    expected = location.get("sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
        raise ImagePromptV2Error("direct location reference missing sha256")
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected.lower():
        raise ImagePromptV2Error("direct location reference file hash mismatch")
    from PIL import Image

    try:
        with Image.open(path) as image:
            image.verify()
    except (OSError, ValueError) as exc:
        raise ImagePromptV2Error("invalid direct location reference image") from exc
    return path


def _location_reference_file(project: Any, location: Any) -> Path:
    """Prefer the lit location rendered for the current light profile.

    Falls back to the validated base location when there is no light profile or
    no current lit file for this location. The published prompt contract still
    references the base location; only the image sent to the generator changes.
    """
    base = _direct_location_file(project, location)
    if not isinstance(location, dict):
        return base
    location_id = str(location.get("location_id") or "")
    if not location_id:
        return base
    try:
        from app.services.plan_cinema import light_images

        lit_locations, profiled = light_images.current_lit_locations(project)
    except Exception as exc:  # noqa: BLE001 — no light data must not break images
        logger.warning(
            "image refs: light locations unavailable ({}: {}) — base location fallback",
            type(exc).__name__,
            exc,
        )
        return base
    if location_id not in profiled:
        return base
    lit = lit_locations.get(location_id)
    if lit is None:
        logger.warning(
            "image refs: lit location {} missing for current profile — base location fallback",
            location_id,
        )
        return base
    return lit


def _same_direct_location(expected: Any, actual: dict[str, Any]) -> bool:
    if not isinstance(expected, dict) or expected.get("ready") is not True:
        return False
    fields = ("code", "id", "location_id", "key", "sha256", "prompt", "layout", "instruction", "view_orientations")
    if any(expected.get(key) != actual.get(key) for key in fields):
        return False
    return Path(str(expected.get("path") or "")).resolve() == Path(str(actual.get("path") or "")).resolve()


def _validate_frame_selection(payload: dict[str, Any], current: dict[str, Any], attrs: dict[str, Any], characters: dict, location: dict, phase: str) -> None:
    selection = payload.get("image_selection")
    if selection is None:
        return
    if not isinstance(selection, dict) or selection.get("kind") not in {"frame", "pair"}:
        raise ImagePromptV2Error("invalid selected frame contract")
    filming = current.get("съемка") or {}
    if selection["kind"] == "pair":
        if filming.get("точность") != "старт/конец" or not filming.get("причина_пары") or not isinstance(payload.get("end"), dict):
            raise ImagePromptV2Error("selected frame pair lacks explicit important-beginning justification")
        return
    source_phase = selection.get("source_phase")
    if phase != "start" or payload.get("end") is not None or source_phase not in {"start", "end"}:
        raise ImagePromptV2Error("selected frame is one ordinary image, not START/END")
    if filming.get("точность") == "старт/конец":
        raise ImagePromptV2Error("selected frame cannot discard an explicit pair")
    source_key = "начало" if source_phase == "start" else "конец"
    source_camera = filming.get(source_key)
    quote = selection.get("source_quote")
    sources = [current.get("действие"), filming.get("задача")]
    if isinstance(source_camera, dict):
        from app.services.plan_cinema.node_frame_selection import _strings

        sources.extend(_strings(source_camera))
    if not isinstance(selection.get("reason"), str) or not selection["reason"].strip() or not isinstance(quote, str) or not quote.strip() or not any(quote in text for text in sources if isinstance(text, str)):
        raise ImagePromptV2Error("selected frame reason must cite the actual shot source")
    from app.services.plan_cinema.direct_prompt_node import _METADATA_TEMPLATE
    from app.services.plan_cinema.direct_shot_prompts import build_card

    expected = build_card(current, attrs, characters, location, _METADATA_TEMPLATE, metadata_only=True)["image_prompt"]
    candidate = expected.get(source_phase)
    state = payload.get("start")
    if expected.get("status") != "ready" or not isinstance(candidate, dict) or not isinstance(state, dict):
        raise ImagePromptV2Error("selected frame source endpoint unavailable")
    if state.get("visible_characters") != candidate.get("visible_characters"):
        raise ImagePromptV2Error("selected frame visible cast does not match its source phase")
    actual_data, expected_data = state.get("shot_data") or {}, candidate.get("shot_data") or {}
    if any(actual_data.get(key) != value for key, value in expected_data.items()):
        raise ImagePromptV2Error("selected frame camera/world data does not match its source phase")
    if not all(fragment in state.get("required_text", []) for fragment in candidate.get("required_text", [])):
        raise ImagePromptV2Error("selected frame lost source endpoint requirements")


async def _ready_previous_reference(
    session: Any,
    project: Any,
    *,
    previous: Mapping[str, Any],
    previous_card: Mapping[str, Any],
    scene_cards: list[dict[str, Any]],
) -> Path:
    """Return the previous frame only when its file and artifact are current.

    The reference is a generated frame, never a location sheet. A missing file,
    a stale prompt hash or a mismatched source fingerprint blocks the dependent
    generation; no earlier frame and no location reference is substituted.
    """
    from sqlalchemy import select

    from app.services.plan_cinema import shots_render

    name = str(previous.get("name") or "previous frame")
    shot_id = str(previous.get("shot_id") or "").strip()
    phase = str(previous.get("phase") or "").strip()
    if not shot_id or phase not in {"start", "end"}:
        raise ImagePromptV2Error(f"reference {name}: invalid previous reference; rebuild prompts")
    if not any(str(card.get("id") or "") == shot_id for card in scene_cards):
        raise ImagePromptV2Error(f"reference {name}: previous frame is no longer in the scene")
    prev_payload = _ready_payload(dict(previous_card))
    prev_state = prev_payload.get(phase)
    if not isinstance(prev_state, Mapping) or not isinstance(prev_state.get("prompt"), str):
        raise ImagePromptV2Error(f"reference {name}: previous prompt is not ready")
    prev_prompt = str(prev_state["prompt"])
    unit_id = shots_render.end_shot_id(shot_id) if phase == "end" else shot_id
    path = shots_render.shot_path(project, unit_id)
    base = Path(project.data_dir)
    if not path.resolve().is_relative_to((base / "shots").resolve()):
        raise ImagePromptV2Error(f"reference {name}: path outside project")
    if not path.is_file() or path.stat().st_size <= 32:
        raise ImagePromptV2Error(f"reference {name}: frame image is not ready; generation waits")
    from PIL import Image

    try:
        with Image.open(path) as image:
            image.verify()
    except (OSError, ValueError) as exc:
        raise ImagePromptV2Error(f"reference {name}: invalid frame image; generation waits") from exc
    rows = (
        await session.execute(
            select(Artifact).where(
                Artifact.project_id == project.id,
                Artifact.kind == ArtifactKind.scene_image,
            ).execution_options(populate_existing=True)
        )
    ).scalars().all()
    matching = [art for art in rows if (art.meta or {}).get("shot_id") == unit_id]
    if len(matching) != 1:
        raise ImagePromptV2Error(f"reference {name}: accepted frame artifact is not ready; generation waits")
    meta = matching[0].meta or {}
    if Path(str(matching[0].path or "")).resolve() != path.resolve():
        raise ImagePromptV2Error(f"reference {name}: artifact path differs; generation waits")
    prompt_hash = hashlib.sha256(prev_prompt.encode("utf-8")).hexdigest()
    if meta.get("prompt_sha256") != prompt_hash:
        raise ImagePromptV2Error(f"reference {name}: frame was drawn for another prompt; regenerate it first")
    if meta.get("source_fingerprint") != prev_payload.get("source_fingerprint"):
        raise ImagePromptV2Error(f"reference {name}: frame source is stale; regenerate it first")
    if meta.get("mtime") != int(path.stat().st_mtime):
        raise ImagePromptV2Error(f"reference {name}: frame file changed after recording; regenerate it first")
    return path


async def resolve_card_refs(
    session: Any, project: Any, card: dict[str, Any], *, phase: str = "start",
) -> ResolvedPrompt:
    """Resolve current appearance refs, one exact crop, and explicit items.

    The caller must serialize access to a shared AsyncSession.
    """
    if phase not in {"start", "end"}:
        raise ImagePromptV2Error(f"unsupported image prompt phase: {phase}")
    payload = _ready_payload(card)
    if phase == "end" and (card.get("съемка") or {}).get("точность") == "одна картинка":
        raise ImagePromptV2Error("одна картинка: END не предусмотрен")
    scenes, characters, backgrounds = await _current_sources(session, project)
    shot_id = card.get("id")
    candidates = [(scene, shot) for scene in scenes for shot in (scene.attrs or {}).get("кадры", [])
                  if isinstance(shot, dict) and shot.get("id") == shot_id]
    if not shot_id or len(candidates) != 1:
        raise ImagePromptV2Error(f"missing or ambiguous current shot: {shot_id}")
    scene, current = candidates[0]
    if phase == "end" and (current.get("съемка") or {}).get("точность") == "одна картинка":
        raise ImagePromptV2Error("одна картинка: END не предусмотрен")
    if current.get("активен") is False:
        raise ImagePromptV2Error(f"inactive current shot: {shot_id}")
    current_payload = _ready_payload(current)
    if current_payload != payload:
        raise ImagePromptV2Error(f"stale image_prompt card: {shot_id}")
    direct_location: dict[str, Any] | None = None
    # A supplied ready direct contract declares its reference data explicitly.
    # Producer labels are audit metadata, not a generation permission gate.
    if isinstance(payload.get("location"), dict):
        from app.services.plan_cinema.direct_shot_images import location_reference
        from app.services.plan_cinema.direct_shot_prompts import source_fingerprint as direct_fingerprint
        from app.services.plan_cinema.locations_render import load_locations

        try:
            locations = await load_locations(session, project)
            attrs = scene.attrs or {}
            scene_code = str(attrs.get("фон") or "").strip()
            card_code = str(current.get("фон_код") or "").strip()
            if card_code and card_code != scene_code:
                # Шот принадлежит своему фону (основному/дочернему): референс
                # выбирается по фон_код именно этого шота, а не сцены целиком.
                direct_location = location_reference(project, attrs, locations, current)
            else:
                direct_location = location_reference(project, attrs, locations)
        except (ValueError, KeyError, OSError) as exc:
            raise ImagePromptV2Error(f"invalid current direct location: {exc}") from exc
        _location_reference_file(project, direct_location)
        saved_location = payload["location"]
        # A newly accepted image of the same declared location is an Images input
        # change. Keep the published prompt, but verify its original sources before
        # substituting the current, independently verified reference bytes.
        if not _same_direct_location(saved_location, direct_location):
            semantic_fields = ("code", "id", "location_id", "prompt", "layout", "instruction", "view_orientations")
            if (saved_location.get("ready") is not True
                    or any(saved_location.get(key) != direct_location.get(key) for key in semantic_fields)
                    or saved_location.get("sha256") == direct_location.get("sha256")):
                raise ImagePromptV2Error("stale direct location contract")
        fresh = direct_fingerprint(current, scene.attrs or {}, characters, direct_location)
        selection = payload.get("image_selection") or {}
        if selection.get("reason") or selection.get("source_quote"):
            _validate_frame_selection(payload, current, scene.attrs or {}, characters, direct_location, phase)
    else:
        from app.services.plan_cinema.image_prompts_v2 import source_fingerprint

        fresh = source_fingerprint(current, scene.attrs or {}, characters, backgrounds)
    state = payload.get(phase)
    if not isinstance(state, dict) or not isinstance(state.get("prompt"), str) or not state["prompt"].strip():
        raise ImagePromptV2Error(f"missing {phase} prompt")
    if direct_location is not None:
        required_fields = {"prompt", "visible_characters", "location"}
        optional_fields = {"shot_data", "required_text", "reference_descriptions", "location_block"}
        if not required_fields <= set(state) or set(state) - required_fields - optional_fields:
            raise ImagePromptV2Error(f"invalid {phase} direct state fields; no background/panel binding allowed")
        if "shot_data" in state and not isinstance(state["shot_data"], Mapping):
            raise ImagePromptV2Error(f"invalid {phase} shot_data: expected mapping")
        if "required_text" in state and (
            not isinstance(state["required_text"], list)
            or any(not isinstance(fragment, str) or not fragment.strip() for fragment in state["required_text"])
        ):
            raise ImagePromptV2Error(f"invalid {phase} required_text: expected nonempty strings")
    visible = state.get("visible_characters")
    if not isinstance(visible, list):
        raise ImagePromptV2Error(f"missing {phase} visible_characters")
    base = Path(project.data_dir)
    refs = []
    for character in visible:
        if (not isinstance(character, dict) or not character.get("position") or not character.get("visibility")):
            raise ImagePromptV2Error(f"invalid {phase} visible character position/visibility")
        code = character.get("code")
        if code not in characters:
            raise ImagePromptV2Error(f"missing current appearance: {code}")
        path = _required_file(base, "characters", code, r"c\d{2,}")
        if path not in refs:
            refs.append(path)
    if direct_location is not None:
        if not _same_direct_location(state.get("location"), payload["location"]):
            raise ImagePromptV2Error(f"stale {phase} direct location contract")
        refs.insert(0, _location_reference_file(project, direct_location))
    else:
        artifacts = await _background_artifacts(session, project)
        refs.append(_sheet_reference(project, state.get("background"), backgrounds, artifacts, scenes))
    items = current.get("предметы", [])
    if not isinstance(items, list):
        raise ImagePromptV2Error("invalid explicit item reference list")
    for code in items:
        path = _required_file(base, "items", code, r"[pi]\d{2,}")
        if path not in refs:
            refs.append(path)
    prompt = state["prompt"]
    chain_state = state.get("shot_data") if isinstance(state.get("shot_data"), Mapping) else {}
    chain_entry_saved = chain_state.get("reference_chain") if isinstance(chain_state, Mapping) else None
    if payload.get("reference_chain_version") == 1:
        from app.services.plan_cinema.prompt_blocks import prompt_suffix
        from app.services.plan_cinema.reference_chain import build_scene_chain

        scene_cards = [
            dict(shot) for shot in (scene.attrs or {}).get("кадры", [])
            if isinstance(shot, dict) and shot.get("активен") is not False
        ]
        chain = build_scene_chain(scene_cards)
        expected_entry = chain.get((str(shot_id), phase))
        if expected_entry is None:
            raise ImagePromptV2Error(f"reference chain missing for {shot_id} {phase}; rebuild prompts")
        stored_entry = chain_state.get("reference_chain")
        has_previous = expected_entry.get("previous") is not None or expected_entry.get("start_fixed") is True
        if has_previous:
            if stored_entry != expected_entry:
                raise ImagePromptV2Error(f"stale reference chain for {shot_id} {phase}; rebuild prompts")
        elif stored_entry is not None and stored_entry != expected_entry:
            raise ImagePromptV2Error(f"stale reference chain for {shot_id} {phase}; rebuild prompts")
        if not prompt.endswith(prompt_suffix(state, card)):
            raise ImagePromptV2Error(
                f"code-owned prompt blocks missing or stale for {shot_id} {phase}; rebuild prompts"
            )
        previous = expected_entry.get("previous")
        if isinstance(previous, Mapping):
            prev_card = next(
                (row for row in scene_cards if str(row.get("id") or "") == str(previous.get("shot_id") or "")),
                None,
            )
            if prev_card is None:
                raise ImagePromptV2Error(f"reference {previous.get('name')}: previous frame is no longer in the scene")
            path = await _ready_previous_reference(
                session, project,
                previous=previous, previous_card=prev_card, scene_cards=scene_cards,
            )
            if path not in refs:
                refs.append(path)
    from app.services.plan_cinema.shots_render import _model_settings

    validate_reference_transport(project, refs, model_slug=_model_settings(project).get("model_slug"))
    if (direct_location is not None or payload.get("source_mode") == "shots_direct_assembled_v1") and len(prompt) > 4900:
        raise ImagePromptV2Error("published Промт картинок exceeds absolute 4900 total; nothing appended or trimmed")
    if direct_location is not None and any(fragment not in prompt for fragment in state.get("required_text", [])):
        from app.services.plan_cinema.prompt_shortening import verified_shortening

        if not verified_shortening(payload, phase, state):
            raise ImagePromptV2Error(f"missing {phase} required_text fragment in published Промт картинок")
    from app.services.montage_prompt_change_refs import apply_montage_reference_choices

    prompt, refs = apply_montage_reference_choices(project, scene, card, state, prompt, refs)
    validate_reference_transport(project, refs, model_slug=_model_settings(project).get("model_slug"))
    if (direct_location is not None or payload.get("source_mode") == "shots_direct_assembled_v1") and len(prompt) > 4900:
        raise ImagePromptV2Error("effective montage prompt exceeds 4900 total; no references dropped")
    material = {"source_fingerprint": fresh, "phase": phase, "prompt": prompt,
                "refs": [{"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in refs]}
    fingerprint = "v2:" + hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return ResolvedPrompt(prompt, refs, fingerprint, fresh)
