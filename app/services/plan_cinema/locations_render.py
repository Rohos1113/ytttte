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
    contract_fields += [field for field in ("reference_contract", "render_contract", "layout", "view_orientations",
                                            "prompt_chars", "trimmed") if field in spec]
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
                   and saved.get("media") == spec["media"]
                   and saved.get("reference_contract") == LOCATION_REFERENCE_CONTRACT
                   and saved.get("layout") == LOCATION_REFERENCE_LAYOUT
                   and (saved.get("view_orientations") or {}) == (spec.get("view_orientations") or {}))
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
        "layout": info.get("layout"), "view_orientations": dict(info.get("view_orientations") or {}),
        "render_contract": info.get("render_contract"), "reference_contract": LOCATION_REFERENCE_CONTRACT,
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
                "layout": spec.get("layout"), "view_orientations": dict(spec.get("view_orientations") or {}),
                "reference_contract": LOCATION_REFERENCE_CONTRACT,
                "render_contract": spec.get("render_contract"),
                "prompt_chars": spec.get("prompt_chars"), "trimmed": spec.get("trimmed"),
                "prompt_trim": spec.get("prompt_trim") or {},
            })
        _publish(project, spec, info)
        from app.services.node_sheet_check import notify_new_image

        notify_new_image(int(project.id), "locations", f"loc:{spec['location_code']}")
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
    progress: dict[str, Any] = {"run_id": run_id, "state": "running", "started_at": _now(), "completed_at": None,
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
            item.update(layout=spec["layout"], view_orientations=dict(spec.get("view_orientations") or {}),
                        render_contract=spec["render_contract"])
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
    return {"items": items, "total": len(items), "ready": sum(item["exists"] for item in items),
            "selected_ready": sum(item["exists"] and item["current_settings_match"] and not item.get("error") for item in items),
            "counts": counts, "progress": {key: value for key, value in run_progress.items() if key != "items"}}
