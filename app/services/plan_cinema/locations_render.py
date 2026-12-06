"""The Locations node: one immutable PNG per physical location.

A location image is either the legacy single top-down geometry sample or — when the
selected card prompt explicitly declares a 2x2 sheet — one file holding four accepted
camera views as panels. Panels are audited against the accepted views by their order
(``panel = index % 4 + 1``, exactly like ``background_sheets.location_sheets``), so
consumers can crop the panel they need instead of guessing from the image content.
The selected media contract is snapshotted for a run and included in its key.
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
from app.services.plan_cinema.background_sheets import POSITIONS
from app.services.step_cancel import StepCancelledError, abort_if_cancelled

SHEET_LAYOUT = "2x2"
#: Contract of a sheet-mode location image: an approved 2x2 sheet of accepted views,
#: not the untextured top-down geometry proxy. Both are valid published references.
SHEET_REFERENCE_CONTRACT = "location_views_2x2"
TOPDOWN_PURPOSE = "canonical_location_topdown_sample"

# A sheet is declared by the card prompt itself (the author writes the four panel
# descriptions); we only accept it when the declaration is unambiguous: a 2x2/four
# panels marker AND the four panel positions in top-left..bottom-right order.
_SHEET_MARK = re.compile(r"\b(?:2\s*[x×]\s*2|four\s+equal\s+panels|four\s+panels|4\s+equal\s+panels)\b", re.I)
_SHEET_POSITION = re.compile(r"\b(top[\s_-]?left|top[\s_-]?right|bottom[\s_-]?left|bottom[\s_-]?right)\b", re.I)


def prompt_char_limit() -> int:
    """Provider ceiling for one image prompt; a sheet prompt is capped, never sent long.

    ``OUTSEE_PROMPT_TARGET_BODY_CHARS`` already reserves the ``[ID: …]`` prefix and the
    uniquify tail, so the sheet body must fit that target, not the raw 4900 maximum.
    """
    from app import generation_options

    return int(getattr(generation_options, "OUTSEE_PROMPT_TARGET_BODY_CHARS", 0)
               or generation_options.OUTSEE_PROMPT_MAX_CHARS)


def _normalized_position(raw: str) -> str:
    return re.sub(r"[\s_]+", "-", raw.strip().lower())


def sheet_declaration(prompt: str) -> dict[str, Any] | None:
    """Explicit 2x2 declaration in the selected prompt, or None for the legacy image.

    The panel-to-view mapping never comes from prose: it is taken from the accepted
    views below. Prose is only the trigger, so an unaudited grid keeps the old single
    image instead of inventing an audit trail.
    """
    if not isinstance(prompt, str):
        return None
    marker = _SHEET_MARK.search(prompt)
    if marker is None:
        return None
    seen: list[str] = []
    for match in _SHEET_POSITION.finditer(prompt):
        position = _normalized_position(match.group(1))
        if not seen or seen[-1] != position:
            seen.append(position)
    if seen[:4] != list(POSITIONS):
        return None
    return {"layout": SHEET_LAYOUT, "marker": marker.group(0), "positions": list(POSITIONS),
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}


def sheet_panels(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    """Panel audit for one location sheet: accepted views in their accepted order.

    The final sheet repeats its last real view when fewer than four views were accepted,
    exactly as background sheets do; a repeated panel is flagged, never silently passed
    off as another camera. No accepted views (a node-local card) means no audited sheet.
    """
    views = attrs.get("виды")
    if not isinstance(views, list) or not views:
        return []
    ids = [view.get("id") if isinstance(view, dict) else None for view in views]
    if any(not isinstance(view_id, str) or not view_id for view_id in ids):
        raise ValueError("нет валидных id принятых видов для аудита панелей листа")
    chunk = ids[:4]
    rows = chunk + [chunk[-1]] * (4 - len(chunk))
    return [{"panel": number, "position": POSITIONS[number - 1], "view_id": view_id,
             "repeated_padding": number > len(chunk)} for number, view_id in enumerate(rows, 1)]


def output_format_block(media: dict[str, Any] | None) -> str:
    """Grid statement only. Format/aspect/size are request parameters, never prompt text."""
    return ("Arrange exactly four equal camera panels in two columns and two rows, forming one 2x2 "
            "grid. Fill the full canvas without padding, letterboxing or stretching.")


def fit_sheet_prompt(prompt: str, *, limit: int | None = None) -> tuple[str, dict[str, Any]]:
    """Deterministically cap a sheet prompt to the provider limit.

    The cap is honest: the manifest keeps ``prompt_chars_before`` and ``trimmed``, and the
    caller refuses to spend a paid request when the four panels no longer survive the cut.
    """
    cap = prompt_char_limit() if limit is None else int(limit)
    text = prompt or ""
    info: dict[str, Any] = {"limit": cap, "prompt_chars": len(text),
                            "prompt_chars_before": len(text), "trimmed": False}
    if len(text) <= cap:
        return text, info
    window = text[:cap]
    cut = -1
    for match in re.finditer(r"\n\n+|[.;]\s", window):
        if match.start() >= cap // 2:
            cut = match.start()
    if cut < 0:
        space = window.rfind(" ")
        cut = space if space >= cap // 2 else cap
    trimmed = text[:cut].rstrip()
    info.update(trimmed=True, prompt_chars=len(trimmed))
    return trimmed, info


def apply_sheet_contract(spec: dict[str, Any], attrs: dict[str, Any]) -> dict[str, Any]:
    """Turn a selected sheet prompt into an audited 2x2 contract, or leave it legacy.

    Panels are audited against the accepted views by their order; the prompt stays the
    author's text (an override already contains its own four-panel composition) and is
    only capped to the provider limit. Nothing is spent when four panels cannot survive.
    """
    prompt = str(spec.get("prompt") or "")
    declaration = sheet_declaration(prompt)
    if declaration is None:
        return spec
    code = str(spec.get("location_code") or "")
    if attrs.get("location_topdown_required"):
        # A 2x2 sheet is four oblique cameras: it cannot stand in for the top-down
        # geometry proxy that Фоны still require. Fail before the paid request instead
        # of silently landing a sheet where a plan view is expected.
        raise ValueError(
            f"{code}: локация требует top-down геометрию как референс фонов — лист 2×2 для неё недопустим"
        )
    panels = sheet_panels(attrs)
    block = output_format_block(spec.get("media"))
    candidate = (block + "\n\n" + prompt) if block else prompt
    fitted, trim = fit_sheet_prompt(candidate)
    if sheet_declaration(fitted) is None:
        locale = f"{code}: " if code else ""
        raise ValueError(
            f"{locale}промпт листа {trim['prompt_chars_before']} симв не влезает в лимит {trim['limit']} "
            "с сохранением четырёх панелей; сократи промпт карточки — платный запрос не отправлен"
        )
    result = {**spec, "prompt": fitted, "prompt_trim": trim,
              "prompt_chars": trim["prompt_chars"], "trimmed": bool(trim["trimmed"]),
              "topdown_prompt_sha256": hashlib.sha256(fitted.encode()).hexdigest()}
    if panels:
        result.update(
            layout=SHEET_LAYOUT, sheet_code=code or str(attrs.get("id") or ""),
            sheet_panels=panels, source_view_ids=[row["view_id"] for row in panels if not row["repeated_padding"]],
            render_contract=SHEET_REFERENCE_CONTRACT, reference_contract=SHEET_REFERENCE_CONTRACT,
            sheet_declaration={"marker": declaration["marker"], "positions": declaration["positions"]},
        )
    return result


def media_settings(project: Any) -> dict[str, Any]:
    from app.services.plan_cinema.backgrounds_render import _model_settings

    settings = _model_settings(project, node_type="locations")
    return dict(settings)


async def load_locations(session: Any, project: Any) -> dict[str, dict[str, Any]]:
    from app.services.plan_cinema.apply import load_backgrounds
    from app.services.plan_cinema.location_card_actions import apply_card_overlay

    backgrounds = await load_backgrounds(session, project)
    accepted = {code: {**attrs, "id": code, "location_code": code}
                for code, attrs in backgrounds.items() if attrs.get("background_plan_version") == 2}
    return apply_card_overlay(project, accepted)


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
    contract_fields += [field for field in ("render_contract", "layout", "sheet_panels",
                                            "source_view_ids", "prompt_chars", "trimmed") if field in spec]
    contract = {field: spec[field] for field in contract_fields}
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
                   and saved.get("media") == spec["media"])
        return {"ready": current, "stale": not current, "key": saved.get("key") or manifest.stem,
                "path": str(path), "manifest": str(manifest), "sha256": saved.get("image_sha256") or "",
                "passport_sha256": saved.get("passport_sha256") or spec["passport_sha256"],
                "source_key": saved.get("source_key") or spec["source_key"],
                "media_settings": saved.get("media") or {}, "dimensions": saved.get("dimensions"),
                "prompt": saved.get("prompt") or "", "style": saved.get("style") or "",
                "location_code": saved.get("location_code") or spec["location_code"],
                "location_id": saved.get("location_id") or spec["location_id"],
                "layout": saved.get("layout") or saved.get("location_image_layout"),
                "sheet_code": saved.get("sheet_code"),
                "sheet_panels": saved.get("sheet_panels") or [],
                "render_contract": saved.get("render_contract") or saved.get("reference_contract"),
                "prompt_chars": saved.get("prompt_chars"),
                "trimmed": bool(saved.get("trimmed")),
                "prompt_trim": saved.get("prompt_trim") or {},
                "reason": "" if current else "Сохранённый вариант с другим промптом или параметрами"}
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
        "layout": info.get("layout"), "sheet_code": info.get("sheet_code"),
        "sheet_panels": info.get("sheet_panels") or [], "render_contract": info.get("render_contract"),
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
) -> bool:
    from app.services.outsee_retry import generate_image_with_retries
    from app.services.plan_cinema.location_artifacts import record_location_artifact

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
        # Keep the historical artifact purpose: scripts and ownership checks are wired to
        # it; the sheet audit lives in meta (layout/sheet_panels/render_contract).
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
            try:
                if recovered is not None:
                    from types import SimpleNamespace

                    result = SimpleNamespace(file_path=recovered)
                else:
                    # gpt передаём: если шлюз отбил промт по модерации, лестница
                    # перепишет текст через GPT и повторит один раз. Без этого
                    # перерисовка по промту проверки падала «пустой картинкой».
                    from app.services.gpt_client import get_gpt_client

                    result = await generate_image_with_retries(None, get_gpt_client(), prompt=spec["prompt"], out_path=temporary,
                        max_attempts_per_prompt=2, gpt_rewrite=False, preserve_prompt=True,
                        model_slug=cfg["model_slug"], aspect_ratio=cfg["aspect_slug"],
                        resolution=cfg["resolution_slug"], quality=cfg["quality_slug"], project_id=project.id)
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
        await record_location_artifact(session, project, code=f"{spec['location_code']}-location-{info['key'][:16]}",
            path=Path(info["path"]), extra={
                "purpose": purpose, "owner_node_type": "locations",
                "location_code": spec["location_code"], "location_id": spec["location_id"],
                "source_key": spec["source_key"], "reference_key": info["key"],
                "fingerprint": spec["fingerprint"], "media_settings": spec["media"],
                "passport_sha256": spec["passport_sha256"], "image_sha256": info["sha256"],
                "prompt": spec["prompt"], "style": spec["style"], "manifest": info["manifest"],
                "layout": spec.get("layout"),
                "source_view_ids": spec.get("source_view_ids") or [],
                "render_contract": spec.get("render_contract"),
                "prompt_chars": spec.get("prompt_chars"), "trimmed": spec.get("trimmed"),
                "prompt_trim": spec.get("prompt_trim") or {},
            })
        _publish(project, spec, info)
        return made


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
) -> tuple[int, int]:
    """Commit each location's status, artifact and publication before the next."""
    locations = await load_locations(session, project)
    if not locations:
        raise ValueError("Нет принятых паспортов локаций: сначала выполни текстовую ноду «Фоны»")
    cfg = media_settings(project)
    run_id = retry_run or uuid.uuid4().hex
    progress = {"run_id": run_id, "state": "running", "started_at": _now(), "completed_at": None,
                "media_settings": cfg, "items": {
                    code: {"code": code, "run_id": run_id, "state": "queued", "error": None,
                           "started_at": None, "completed_at": None, "updated_at": _now()}
                    for code in locations}}
    failures: dict[str, str] = {}
    details: dict[str, Any] = {}
    await _save_progress(session, project, progress, failures, details, initial=True)
    rendered = skipped = 0
    for code, attrs in locations.items():
        row = progress["items"][code]
        row.update(state="running", started_at=_now(), updated_at=_now())
        await _save_progress(session, project, progress, failures, details)
        try:
            spec = location_spec(project, attrs, media=cfg)
            row["fingerprint"] = spec["fingerprint"]
            made = await _render_location(session, project, spec, retry_run=retry_run)
        except (StepCancelledError, asyncio.CancelledError):
            row.update(state="error", error="Остановлено пользователем", completed_at=_now(), updated_at=_now())
            progress.update(state="cancelled", completed_at=_now())
            await _save_progress(session, project, progress, failures, details)
            raise
        except Exception as exc:  # noqa: BLE001
            reason = str(exc)[:1000]
            failures[code] = reason
            details[code] = {"error": reason, "fingerprint": row.get("fingerprint"), "run_id": run_id, "at": _now()}
            row.update(state="error", error=reason, completed_at=_now(), updated_at=_now())
            logger.warning("[#{}] locations {} run={}: {}: {}", project.id, code, run_id, type(exc).__name__, reason)
            await _save_progress(session, project, progress, failures, details)
            continue
        rendered += int(made)
        skipped += int(not made)
        row.update(state="ready", error=None, completed_at=_now(), updated_at=_now(), reused=not made)
        await _save_progress(session, project, progress, failures, details, publication_code=code)
        logger.info("[#{}] locations {} run={}: {}", project.id, code, run_id, "ready" if made else "reused")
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
        item: dict[str, Any] = {
            "code": code, "name": attrs.get("место") or code, "location_id": attrs.get("location_id"),
            "source_key": attrs.get("source_key"), "prompt": "", "selected_prompt": "", "exists": False,
            "preview_url": None, "path": None, "media_settings": cfg, "selected_media_settings": cfg,
            "current_settings_match": False, "stale": False, "stale_reason": None,
            "error": errors.get(code) or item_progress.get("error"), "progress": item_progress,
            "state": item_progress["state"], "description": attrs.get("описание") or "",
            "is_local": bool(attrs.get("_location_local")),
        }
        try:
            spec = location_spec(project, attrs, media=cfg)
            item["selected_prompt"] = spec["prompt"]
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
                panels = [dict(row) for row in info.get("sheet_panels") or [] if isinstance(row, dict)]
                if info.get("layout") == SHEET_LAYOUT and panels:
                    # One image, four audited panels: the UI labels positions and the
                    # consumer crops by position; the preview stays the whole sheet.
                    sheet_code = info.get("sheet_code") or code
                    item.update(layout=SHEET_LAYOUT, sheet_code=sheet_code,
                                panels=panels, sheets=[{"sheet_code": sheet_code, "panels": panels}])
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
    return {"items": items, "total": len(items), "ready": sum(item["exists"] for item in items),
            "selected_ready": sum(item["exists"] and item["current_settings_match"] and not item.get("error") for item in items),
            "counts": counts, "progress": {key: value for key, value in run_progress.items() if key != "items"}}
