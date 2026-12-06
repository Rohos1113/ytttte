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
    payload = card.get("image_prompt_v2")
    if not isinstance(payload, dict) or payload.get("version") != 2:
        raise ImagePromptV2Error("invalid image_prompt_v2 contract")
    status = payload.get("status")
    if status != "ready":
        reasons = payload.get("reasons")
        detail = "; ".join(str(reason) for reason in reasons) if isinstance(reasons, list) else ""
        raise ImagePromptV2Error(f"image_prompt_v2 {status or 'invalid_status'}: {detail}")
    if payload.get("reasons") != []:
        raise ImagePromptV2Error("ready image_prompt_v2 has unresolved reasons")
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
    cache_key = hashlib.sha256(raw + cache_material.encode()).hexdigest()
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f"{cache_key}.png"
    if not target.is_file() or target.read_bytes() != crop_bytes:
        tmp = cache_dir / f"{cache_key}-{uuid.uuid4().hex}.part"
        try:
            tmp.write_bytes(crop_bytes)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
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


def _same_direct_location(expected: Any, actual: dict[str, Any]) -> bool:
    if not isinstance(expected, dict) or expected.get("ready") is not True:
        return False
    fields = ("code", "id", "location_id", "key", "sha256", "prompt", "layout", "instruction")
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

    expected = build_card(current, attrs, characters, location, _METADATA_TEMPLATE, metadata_only=True)["image_prompt_v2"]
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
        raise ImagePromptV2Error(f"stale image_prompt_v2 card: {shot_id}")
    direct_location: dict[str, Any] | None = None
    if payload.get("source_mode") == "shots_direct_v1":
        raise ImagePromptV2Error("Собери промт через ноду Промт картинок; ad-hoc direct compiler не публикует финальный промт")
    if payload.get("source_mode") == "shots_direct_node_v1":
        if not isinstance(payload.get("prompt_node"), str) or not payload["prompt_node"].strip():
            raise ImagePromptV2Error("missing Промт картинок node provenance")
        from app.services.plan_cinema.direct_shot_images import location_reference
        from app.services.plan_cinema.direct_shot_prompts import source_fingerprint as direct_fingerprint

        try:
            direct_location = location_reference(project, scene.attrs or {}, backgrounds)
        except (ValueError, KeyError, OSError) as exc:
            raise ImagePromptV2Error(f"invalid current direct location: {exc}") from exc
        _direct_location_file(project, direct_location)
        if not _same_direct_location(payload.get("location"), direct_location):
            raise ImagePromptV2Error("stale direct location contract")
        fresh = direct_fingerprint(current, scene.attrs or {}, characters, direct_location)
        _validate_frame_selection(payload, current, scene.attrs or {}, characters, direct_location, phase)
    elif payload.get("source_mode") not in (None, ""):
        raise ImagePromptV2Error("unknown image prompt source_mode")
    else:
        from app.services.plan_cinema.image_prompts_v2 import source_fingerprint

        fresh = source_fingerprint(current, scene.attrs or {}, characters, backgrounds)
    if fresh != payload["source_fingerprint"]:
        raise ImagePromptV2Error(f"stale source_fingerprint: {shot_id}")
    state = payload.get(phase)
    if not isinstance(state, dict) or not isinstance(state.get("prompt"), str) or not state["prompt"].strip():
        raise ImagePromptV2Error(f"missing {phase} prompt")
    if direct_location is not None:
        required_fields = {"prompt", "visible_characters", "location"}
        optional_fields = {"shot_data", "required_text"}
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
        if not _same_direct_location(state.get("location"), direct_location):
            raise ImagePromptV2Error(f"stale {phase} direct location contract")
        refs.insert(0, _direct_location_file(project, direct_location))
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
    from app.services.plan_cinema.shots_render import _model_settings

    validate_reference_transport(project, refs, model_slug=_model_settings(project).get("model_slug"))
    prompt = state["prompt"]
    if direct_location is not None and len(prompt) > 4900:
        raise ImagePromptV2Error("published Промт картинок exceeds absolute 4900 total; nothing appended or trimmed")
    if direct_location is not None and any(fragment not in prompt for fragment in state.get("required_text", [])):
        raise ImagePromptV2Error(f"missing {phase} required_text fragment in published Промт картинок")
    material = {"source_fingerprint": fresh, "phase": phase, "prompt": prompt,
                "refs": [{"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in refs]}
    fingerprint = "v2:" + hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return ResolvedPrompt(prompt, refs, fingerprint, fresh)
