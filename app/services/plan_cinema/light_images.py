"""Two canvas image nodes: lit location references and lit frame images.

The base ``locations`` and ``images`` nodes keep owning their files.  This
module writes only to ``light_nodes/``: one manifest + PNG per successful
generation.  A manifest is the unit of provenance; it records the base image
hash, the location profile hash and (for frames) the lit-location hash, so a
later change can be detected instead of silently reusing a mismatched image.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from loguru import logger

from app.services.plan_cinema import location_lights as lights

LOCATIONS_NODE_TYPE = "locations_light"
FRAMES_NODE_TYPE = "images_light"
LIGHT_NODES_DIR = "light_nodes"
LOCATIONS_SUBDIR = "locations"
FRAMES_SUBDIR = "frames"
SELECTIONS_FILE = "selected_versions.json"
_LOCKS: dict[str, asyncio.Lock] = {}
_LIT_LOCATION_CACHE: dict[str, tuple[tuple[int, int, int], dict[str, Path], frozenset[str]]] = {}

ProgressCallback = Callable[[int, int], Awaitable[None]]


async def _notify_progress(
    callback: ProgressCallback | None, project: Any, done: int, total: int
) -> None:
    if callback is None:
        return
    try:
        await callback(done, total)
    except Exception:  # noqa: BLE001 — прогресс не должен ронять генерацию
        logger.debug(
            "[#{}] light progress callback failed: {}",
            getattr(project, "id", "?"),
            exc_info=True,
        )


class LightImageError(RuntimeError):
    """A light image cannot be prepared or generated."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha_text(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip()).strip("._") or "item"


def _unique_path(path: Path, *, force: bool) -> Path:
    if not force or not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for _ in range(20):
        candidate = path.with_name(f"{stem}-{uuid.uuid4().hex[:8]}{suffix}")
        if not candidate.exists():
            return candidate
    raise LightImageError("не удалось выделить имя файла")


def _url(path: Path | str, sha: str | None = None) -> str:
    query = {"path": str(path)}
    if sha:
        query["v"] = sha
    return "/api/files?" + urlencode(query)


def _image_ok(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 32
    except OSError:
        return False


def _dir(project: Any, sub: str) -> Path:
    return Path(project.data_dir) / LIGHT_NODES_DIR / sub


def _manifest_dir(project: Any, sub: str) -> Path:
    return _dir(project, sub)


def _lock(project_id: Any, node_key: str) -> asyncio.Lock:
    return _LOCKS.setdefault(f"{project_id}:{node_key}", asyncio.Lock())


def _item_lock(project_id: Any, kind: str, item_id: str) -> asyncio.Lock:
    return _LOCKS.setdefault(f"{project_id}:{kind}:{item_id}", asyncio.Lock())


def prompt_limit() -> int:
    from app.generation_options import OUTSEE_PROMPT_MAX_CHARS

    return int(OUTSEE_PROMPT_MAX_CHARS)


def _model_settings(project: Any, *, node_key: str, node_type: str) -> dict[str, Any]:
    from app.generation_options import IMAGE_GENERATORS_BY_ID
    from app.services.vibecode_catalog import resolve_node_media_settings

    media = resolve_node_media_settings(project, node_key=node_key, node_type=node_type)
    generator = IMAGE_GENERATORS_BY_ID.get(str(media.get("image_generator_id") or ""))
    return {
        "model_slug": getattr(generator, "outsee_slug", None),
        "aspect_slug": media.get("aspect_slug") or "9:16",
        "resolution_slug": media.get("resolution_slug") or "2K",
        "quality_slug": media.get("quality_slug"),
        "image_generator_id": media.get("image_generator_id"),
    }


def build_location_prompt(profile: Mapping[str, Any]) -> str:
    """Prompt for a new light pass over the accepted base location image."""
    block = lights.profile_block(profile)
    if not block:
        raise LightImageError("у локации нет промта света")
    return (
        "BOLD CINEMATIC RELIGHTING PASS. ATTACHED IMAGE 1 is the accepted location reference on one "
        "vertical 9:16 canvas: EXACTLY TWO horizontal views of ONE physical location, stacked top and "
        "bottom, with the existing thin divider. Re-light it dramatically with the "
        "design below. Relight BOTH stacked views; neither view may keep the reference lighting. The "
        "lighting, shadows, color, atmosphere and material contrast must change unmistakably at first glance "
        "— not a weak color grade. Make existing screens, lamps or fires brighter when the lighting design "
        "calls for it, but keep their shape, frame and internal detail and never clip them to blank white. "
        "Do not add new light-source objects. HARD LOCK: keep the "
        "two-view layout, both cameras and their viewing directions, the framing, architecture, every "
        "object, object count, position, proportion, silhouette, material and lettering exactly. Do not "
        "redraw, replace, add, remove, mirror, crop or recompute anything. One set seen from two sides, "
        "not two rooms.\n\n"
        + block
    )


def build_frame_prompt(profile: Mapping[str, Any]) -> str:
    """Prompt for relighting the already generated frame without recomposing it."""
    block = lights.profile_block(profile)
    if not block:
        raise LightImageError("у локации нет промта света")
    return (
        "BOLD CINEMATIC RELIGHTING PASS. ATTACHED IMAGE 1 is the finished frame to relight. Re-light it "
        "dramatically with the design below: the lighting, shadows, color, atmosphere and material "
        "contrast must change unmistakably. Make existing screens, lamps or fires brighter "
        "only when the lighting design calls for it, but keep their shape and detail and never clip them. "
        "HARD LOCK: preserve the "
        "composition exactly, including camera, framing, crop, aspect ratio, pose, action, all people, "
        "clothing, objects, their identities, counts, positions, proportions and silhouettes, the room "
        "geometry and every story detail. ATTACHED IMAGE 2 is the location reference for THIS light "
        "(two opposite views of the set). "
        "Use Image 2 only to understand the place and its lighting; do NOT copy its two-panel layout into "
        "the frame and do not recompose, redraw or replace Image 1. Do not add, remove, replace, mirror or "
        "move any object, and do not invent new objects, light sources, props, people, creatures, "
        "architecture or text.\n\n"
        + block
    )


def _validate_generation(project: Any, *, prompt: str, refs: list[Path], cfg: Mapping[str, Any]) -> None:
    from app.services.plan_cinema.image_prompt_refs_v2 import validate_reference_transport

    limit = prompt_limit()
    if len(prompt) > limit:
        raise LightImageError(f"промт света длиннее лимита {limit}: {len(prompt)}")
    validate_reference_transport(project, refs, model_slug=cfg.get("model_slug"))


async def _generate(
    project: Any,
    *,
    prompt: str,
    out_path: Path,
    refs: list[Path],
    cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """One paid call.  Never silently retries a completed generation."""
    from app.services.img_streams import acquire_image_slot
    from app.services.outsee_retry import generate_image_with_retries

    if not prompt.strip():
        raise LightImageError("пустой промт генерации")
    for ref in refs:
        if not ref.is_file():
            raise LightImageError(f"нет референса: {ref}")
    _validate_generation(project, prompt=prompt, refs=refs, cfg=cfg)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".part")
    tmp.unlink(missing_ok=True)
    try:
        async with acquire_image_slot():
            await generate_image_with_retries(
                None,
                None,
                prompt=prompt,
                out_path=tmp,
                max_attempts_per_prompt=1,
                gpt_rewrite=False,
                preserve_prompt=True,
                model_slug=cfg.get("model_slug"),
                aspect_ratio=cfg.get("aspect_slug"),
                resolution=cfg.get("resolution_slug"),
                quality=cfg.get("quality_slug"),
                reference_image=refs,
                project_id=getattr(project, "id", None),
            )
        if not _image_ok(tmp):
            raise LightImageError("провайдер не вернул изображение")
        from PIL import Image

        try:
            with Image.open(tmp) as image:
                image.verify()
                width, height = image.size
        except Exception as exc:  # noqa: BLE001
            raise LightImageError(f"провайдер вернул не изображение: {exc}") from exc
        os.replace(tmp, out_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return {
        "dimensions": [int(width), int(height)],
        "image_sha256": _sha_file(out_path),
        "size": out_path.stat().st_size,
    }


def _read_manifests(project: Any, sub: str) -> list[dict[str, Any]]:
    """All readable manifests of one light-node kind, newest first."""
    root = _manifest_dir(project, sub)
    if not root.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    try:
        paths = sorted(root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        image_path = Path(str(payload.get("image_path") or ""))
        if not _image_ok(image_path):
            continue
        payload["_manifest"] = str(path)
        rows.append(payload)
    return rows


def _matching_location_manifest(
    manifests: list[dict[str, Any]],
    *,
    location_id: str,
    profile_sha: str,
    base_sha: str,
    code: str | None = None,
) -> dict[str, Any] | None:
    for row in manifests:
        if str(row.get("location_id") or "") != str(location_id):
            continue
        if code is not None and str(row.get("location_code") or "") != str(code):
            continue
        if str(row.get("profile_sha") or "") != str(profile_sha):
            continue
        if str(row.get("base_sha256") or "") != str(base_sha):
            continue
        if _image_ok(Path(str(row.get("image_path") or ""))):
            return row
    return None


def _current_frame_manifest(
    manifests: list[dict[str, Any]],
    *,
    shot_id: str,
    profile_sha: str,
    frame_sha: str,
    lit_location_sha: str,
) -> dict[str, Any] | None:
    for row in manifests:
        if str(row.get("shot_id") or "") != str(shot_id):
            continue
        if str(row.get("profile_sha") or "") != str(profile_sha):
            continue
        if str(row.get("base_frame_sha256") or "") != str(frame_sha):
            continue
        if str(row.get("lit_location_sha256") or "") != str(lit_location_sha):
            continue
        if _image_ok(Path(str(row.get("image_path") or ""))):
            return row
    return None


def _write_manifest(project: Any, sub: str, path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    try:
        tmp.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise LightImageError(f"не удалось сохранить манифест: {path}") from exc


def _selections_path(project: Any) -> Path:
    return Path(project.data_dir) / LIGHT_NODES_DIR / SELECTIONS_FILE


def _read_selections(project: Any) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {LOCATIONS_SUBDIR: {}, FRAMES_SUBDIR: {}}
    try:
        raw = json.loads(_selections_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return result
    if not isinstance(raw, Mapping):
        return result
    for sub in (LOCATIONS_SUBDIR, FRAMES_SUBDIR):
        source = raw.get(sub)
        if isinstance(source, Mapping):
            result[sub] = {
                str(unit): str(filename)
                for unit, filename in source.items()
                if str(unit) and str(filename)
            }
    return result


def _write_selections(project: Any, selections: Mapping[str, Mapping[str, str]]) -> None:
    path = _selections_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        sub: dict(selections.get(sub) or {})
        for sub in (LOCATIONS_SUBDIR, FRAMES_SUBDIR)
    }
    tmp = path.with_name(path.name + ".part")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise LightImageError(f"не удалось сохранить выбор версии: {path}") from exc


def _selected_row(
    rows: list[dict[str, Any]],
    selections: Mapping[str, Mapping[str, str]],
    sub: str,
    unit_key: str,
) -> dict[str, Any] | None:
    filename = str((selections.get(sub) or {}).get(str(unit_key)) or "")
    if not filename:
        return None
    for row in rows:
        if Path(str(row.get("_manifest") or "")).name == filename:
            return row
    return None


def _version_payload(
    row: Mapping[str, Any], *, active: bool, selected: bool, coherent: bool
) -> dict[str, Any]:
    return {
        "image_path": str(row.get("image_path") or ""),
        "image_sha256": str(row.get("image_sha256") or ""),
        "preview_url": _url(str(row.get("image_path") or ""), row.get("image_sha256")),
        "created_at": row.get("created_at"),
        "profile_revision": row.get("profile_revision"),
        "profile_sha": row.get("profile_sha"),
        "prompt_chars": len(str(row.get("prompt") or "")),
        "active": bool(active),
        "selected": bool(selected),
        "coherent": bool(coherent),
    }


async def _clear_selection(project: Any, sub: str, unit_key: str) -> None:
    """A fresh generation becomes current; drop an older manual pick."""
    lock = _item_lock(project.id, "light_select", f"{sub}:{unit_key}")
    async with lock:
        selections = _read_selections(project)
        if selections[sub].pop(str(unit_key), None) is not None:
            _write_selections(project, selections)


async def select_light_version(
    project: Any,
    *,
    sub: str,
    unit_key: str,
    image_path: str,
    image_sha256: str | None = None,
) -> dict[str, Any]:
    """Choose any saved light-node image as current for its unit."""
    if sub not in (LOCATIONS_SUBDIR, FRAMES_SUBDIR):
        raise LightImageError(f"неизвестный тип световой ноды: {sub}")
    field = "location_code" if sub == LOCATIONS_SUBDIR else "shot_id"
    requested_path = str(image_path or "").strip()
    if not requested_path:
        raise LightImageError("не указан путь выбранной картинки")
    try:
        resolved = Path(requested_path).resolve()
        root = _dir(project, sub).resolve()
    except OSError as exc:
        raise LightImageError("не удалось разобрать путь выбранной картинки") from exc
    if root not in resolved.parents:
        raise LightImageError("выбранная картинка не относится к этой ноде")
    rows = _read_manifests(project, sub)
    unit_rows = [row for row in rows if str(row.get(field) or "") == str(unit_key)]
    target = None
    for row in unit_rows:
        try:
            if Path(str(row.get("image_path") or "")).resolve() == resolved:
                target = row
                break
        except OSError:
            continue
    if target is None:
        raise LightImageError("выбранная версия не найдена в истории этой ноды")
    selected_sha = str(target.get("image_sha256") or "")
    if image_sha256 and str(image_sha256) != selected_sha:
        raise LightImageError("выбранная версия изменилась, обновите историю")
    lock = _item_lock(project.id, "light_select", f"{sub}:{unit_key}")
    async with lock:
        selections = _read_selections(project)
        selections[sub][str(unit_key)] = Path(str(target.get("_manifest") or "")).name
        _write_selections(project, selections)
    return {
        "selected": True,
        "sub": sub,
        "unit_key": str(unit_key),
        "image_path": str(target.get("image_path") or ""),
        "image_sha256": selected_sha,
    }


async def location_cards(session: Any, project: Any) -> list[dict[str, Any]]:
    """Current base location images, one card per physical location."""
    from app.services.plan_cinema.locations_render import gallery

    data = await gallery(session, project)
    by_location: dict[str, dict[str, Any]] = {}
    for item in data.get("items") or []:
        if not item.get("exists") or not item.get("path"):
            continue
        path = Path(str(item["path"]))
        if not _image_ok(path):
            continue
        location_id = str(item.get("location_id") or "")
        code = str(item.get("code") or "")
        if not location_id or not code:
            continue
        row = {
            "code": code,
            "location_id": location_id,
            "name": str(item.get("name") or location_id),
            "path": str(path),
            "sha256": str(item.get("sha256") or _sha_file(path)),
            "preview_url": str(item.get("preview_url") or _url(path)),
            "dimensions": item.get("dimensions"),
            "media_settings": dict(item.get("media_settings") or {}),
        }
        previous = by_location.get(location_id)
        if previous is not None:
            try:
                if path.stat().st_mtime <= Path(previous["path"]).stat().st_mtime:
                    continue
            except OSError:
                continue
        by_location[location_id] = row
    return sorted(by_location.values(), key=lambda row: (row["name"], row["location_id"]))


async def location_gallery(session: Any, project: Any) -> dict[str, Any]:
    base = await location_cards(session, project)
    profiles = lights.load_profiles(project)
    manifests = _read_manifests(project, LOCATIONS_SUBDIR)
    selections = _read_selections(project)
    items: list[dict[str, Any]] = []
    ready = 0
    stale = 0
    for card in base:
        profile = lights.profile_for(profiles, card["location_id"])
        profile_sha = str((profile or {}).get("profile_sha") or "")
        unit_rows = [
            row
            for row in manifests
            if str(row.get("location_code") or "") == card["code"]
        ]
        latest = unit_rows[0] if unit_rows else None
        coherent = next(
            (
                row
                for row in unit_rows
                if profile
                and str(row.get("profile_sha") or "") == profile_sha
                and str(row.get("base_sha256") or "") == card["sha256"]
            ),
            None,
        )
        selected_row = _selected_row(unit_rows, selections, LOCATIONS_SUBDIR, card["code"])
        shown = selected_row or coherent or latest
        if shown is not None:
            current_ok = bool(
                profile
                and str(shown.get("profile_sha") or "") == profile_sha
                and str(shown.get("base_sha256") or "") == card["sha256"]
            )
            if current_ok:
                state = "ready"
                ready += 1
            elif profile:
                state = "stale"
                stale += 1
            else:
                state = "no_profile"
        elif profile:
            state = "missing"
        else:
            state = "no_profile"
        versions = [
            _version_payload(
                row,
                active=row is shown,
                selected=row is selected_row,
                coherent=bool(
                    profile
                    and str(row.get("profile_sha") or "") == profile_sha
                    and str(row.get("base_sha256") or "") == card["sha256"]
                ),
            )
            for row in unit_rows
        ]
        items.append(
            {
                "code": card["code"],
                "location_id": card["location_id"],
                "name": card["name"],
                "base_preview_url": card["preview_url"],
                "base_sha256": card["sha256"],
                "preview_url": _url(shown["image_path"], shown.get("image_sha256")) if shown else None,
                "image_path": shown.get("image_path") if shown else None,
                "image_sha256": shown.get("image_sha256") if shown else None,
                "dimensions": shown.get("dimensions") if shown else None,
                "state": state,
                "prompt": (shown or {}).get("prompt") or "",
                "profile": {
                    "revision": int((profile or {}).get("revision") or 0),
                    "profile_sha": profile_sha,
                    "lighting": str((profile or {}).get("lighting") or ""),
                    "effects": str((profile or {}).get("effects") or ""),
                },
                "stale": state == "stale",
                "error": "Профиль света ещё не рассчитан" if state == "no_profile" else None,
                "selected": selected_row is not None,
                "version_count": len(unit_rows),
                "versions": versions,
            }
        )
    return {
        "items": items,
        "total": len(items),
        "ready": ready,
        "stale": stale,
        "profiles_count": int(profiles.get("count") or len(profiles.get("locations") or {})),
    }


async def _register_location_manifest(
    project: Any,
    *,
    card: Mapping[str, Any],
    profile: Mapping[str, Any],
    prompt: str,
    out_path: Path,
    info: Mapping[str, Any],
    cfg: Mapping[str, Any],
    force: bool,
) -> dict[str, Any]:
    profile_sha = str(profile.get("profile_sha") or "")
    payload = {
        "kind": "locations_light",
        "location_code": card["code"],
        "location_id": card["location_id"],
        "location_name": card["name"],
        "base_path": card["path"],
        "base_sha256": card["sha256"],
        "profile_sha": profile_sha,
        "profile_revision": int(profile.get("revision") or 0),
        "profile_prompt": prompt,
        "prompt": prompt,
        "image_path": str(out_path),
        "image_sha256": info.get("image_sha256"),
        "dimensions": info.get("dimensions"),
        "media_settings": dict(cfg),
        "force": bool(force),
        "created_at": _now(),
    }
    manifest = out_path.with_suffix(".json")
    _write_manifest(project, LOCATIONS_SUBDIR, manifest, payload)
    payload["_manifest"] = str(manifest)
    return payload


async def _render_one_location(
    project: Any,
    *,
    card: Mapping[str, Any],
    profile: Mapping[str, Any],
    cfg: Mapping[str, Any],
    force: bool,
    existing: list[dict[str, Any]],
) -> dict[str, Any]:
    profile_sha = str(profile.get("profile_sha") or "")
    if not force:
        found = _matching_location_manifest(
            existing,
            location_id=card["location_id"],
            profile_sha=profile_sha,
            base_sha=card["sha256"],
            code=card["code"],
        )
        if found is not None:
            return {"made": False, "manifest": found}
    prompt = build_location_prompt(profile)
    fingerprint = _sha_text(
        {
            "kind": "locations_light",
            "location_id": card["location_id"],
            "base_sha256": card["sha256"],
            "profile_sha": profile_sha,
            "prompt": prompt,
            "model_settings": cfg,
        }
    )
    root = _dir(project, LOCATIONS_SUBDIR)
    root.mkdir(parents=True, exist_ok=True)
    out_path = _unique_path(root / f"{_safe_name(card['code'])}-{fingerprint[:16]}.png", force=force)
    lock = _item_lock(project.id, "location_light", card["code"])
    async with lock:
        if not force:
            current = _matching_location_manifest(
                _read_manifests(project, LOCATIONS_SUBDIR),
                location_id=card["location_id"],
                profile_sha=profile_sha,
                base_sha=card["sha256"],
                code=card["code"],
            )
            if current is not None:
                return {"made": False, "manifest": current}
        info = await _generate(
            project,
            prompt=prompt,
            out_path=out_path,
            refs=[Path(card["path"])],
            cfg=cfg,
        )
        manifest = await _register_location_manifest(
            project,
            card=card,
            profile=profile,
            prompt=prompt,
            out_path=out_path,
            info=info,
            cfg=cfg,
            force=force,
        )
        await _clear_selection(project, LOCATIONS_SUBDIR, card["code"])
    logger.info(
        "[#{}] locations_light: {} ({}) — {}",
        getattr(project, "id", "?"),
        card["code"],
        card["location_id"],
        "made" if manifest else "reused",
    )
    return {"made": True, "manifest": manifest}


async def render_locations_light(
    session: Any,
    project: Any,
    *,
    node_key: str,
    force: bool = False,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    base = await location_cards(session, project)
    if not base:
        raise LightImageError("Нет готовых базовых изображений локаций: сначала нода «Локации»")
    profiles = lights.load_profiles(project)
    cfg = _model_settings(project, node_key=node_key, node_type=LOCATIONS_NODE_TYPE)
    manifests = _read_manifests(project, LOCATIONS_SUBDIR)
    from app.services.img_streams import get_img_streams

    streams = get_img_streams(project)
    if streams <= 0:
        raise LightImageError("Генерация изображений отключена: img_streams=0")
    semaphore = asyncio.Semaphore(streams)
    failures: dict[str, str] = {}
    generated = reused = processed = 0
    total = len(base)
    progress_lock = asyncio.Lock()
    await _notify_progress(on_progress, project, 0, total)

    async def report_progress() -> None:
        async with progress_lock:
            await _notify_progress(on_progress, project, processed, total)

    async def one(card: dict[str, Any]) -> None:
        nonlocal generated, reused, processed
        try:
            profile = lights.profile_for(profiles, card["location_id"])
            if profile is None or not lights.has_profile(profile):
                failures[card["code"]] = "Нет профиля света для локации"
                return
            try:
                async with semaphore:
                    result = await _render_one_location(
                        project,
                        card=card,
                        profile=profile,
                        cfg=cfg,
                        force=force,
                        existing=manifests,
                    )
            except Exception as exc:  # noqa: BLE001 — один item не должен терять остальные
                failures[card["code"]] = str(exc)[:500]
                logger.warning(
                    "[#{}] locations_light {}: {}", getattr(project, "id", "?"), card["code"], exc
                )
                return
            if result.get("made"):
                generated += 1
            else:
                reused += 1
        finally:
            processed += 1
            await report_progress()

    await asyncio.gather(*(one(card) for card in base))
    if failures:
        details = "; ".join(f"{key}: {value}" for key, value in sorted(failures.items()))
        raise LightImageError(f"Не освещены локации ({len(failures)}): {details}")
    return {"generated": generated, "reused": reused, "total": total}


async def regenerate_location_light(
    session: Any, project: Any, *, code: str, node_key: str
) -> dict[str, Any]:
    base = await location_cards(session, project)
    card = next((row for row in base if row["code"] == code), None)
    if card is None:
        raise LightImageError(f"Локация не найдена или базовое изображение не готово: {code}")
    profile = lights.profile_for(lights.load_profiles(project), card["location_id"])
    if profile is None or not lights.has_profile(profile):
        raise LightImageError("Нет профиля света для локации")
    cfg = _model_settings(project, node_key=node_key, node_type=LOCATIONS_NODE_TYPE)
    result = await _render_one_location(
        project,
        card=card,
        profile=profile,
        cfg=cfg,
        force=True,
        existing=[],
    )
    return {"item": result}


def _scene_location_ids(
    frames: list[Any], plan: Mapping[str, Any] | None
) -> dict[int, str]:
    out: dict[int, str] = {}
    bindings = (plan or {}).get("scenes") or {}
    for frame in frames:
        try:
            number = int(getattr(frame, "number", 0) or 0)
        except (TypeError, ValueError):
            continue
        attrs = getattr(frame, "attrs", None) or {}
        passport = attrs.get("паспорт_локации") if isinstance(attrs, Mapping) else None
        location_id = str((passport or {}).get("id") or "") if isinstance(passport, Mapping) else ""
        if not location_id:
            binding = bindings.get(str(number))
            location_id = str((binding or {}).get("location_id") or "") if isinstance(binding, Mapping) else ""
        if location_id:
            out[number] = location_id
    return out


async def frame_cards(session: Any, project: Any) -> list[dict[str, Any]]:
    """Existing base frame images, one card per shot card that has a PNG."""
    from app.services.plan_cinema.apply import load_scenes
    from app.services.plan_cinema.shots_render import shot_path

    frames = await load_scenes(session, project)
    try:
        plan = lights.spatial_plan(project)
    except lights.LocationLightError:
        plan = None
    scene_locations = _scene_location_ids(frames, plan)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for frame in frames:
        attrs = getattr(frame, "attrs", None) or {}
        frame_number = int(getattr(frame, "number", 0) or 0)
        location_id = scene_locations.get(frame_number, "")
        for card in attrs.get("кадры") or []:
            if not isinstance(card, dict):
                continue
            shot_id = str(card.get("id") or "").strip()
            if not shot_id or shot_id in seen or card.get("активен") is False:
                continue
            if "image_prompt" not in card and not str(card.get("промт_картинки") or "").strip():
                continue
            path = shot_path(project, shot_id)
            if not _image_ok(path):
                continue
            seen.add(shot_id)
            out.append(
                {
                    "shot_id": shot_id,
                    "frame_number": frame_number,
                    "location_id": location_id,
                    "base_path": str(path),
                    "base_sha256": _sha_file(path),
                    "base_preview_url": _url(path, _sha_file(path)),
                    "base_dimensions": None,
                }
            )
    return sorted(out, key=lambda row: (row["frame_number"], row["shot_id"]))


def _location_contexts(
    session_base: list[dict[str, Any]],
    profiles: Mapping[str, Any],
    location_manifests: list[dict[str, Any]],
    selections: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, dict[str, Any]]:
    """location_id → {base, profile, lit} for current coherent items."""
    out: dict[str, dict[str, Any]] = {}
    by_location = {row["location_id"]: row for row in session_base}
    for location_id, base in by_location.items():
        profile = lights.profile_for(profiles, location_id)
        if profile is None or not lights.has_profile(profile):
            out[location_id] = {"base": base, "profile": None, "lit": None}
            continue
        lit = None
        for row in location_manifests:
            if str(row.get("location_id") or "") != location_id:
                continue
            if str(row.get("profile_sha") or "") != str(profile.get("profile_sha") or ""):
                continue
            if str(row.get("base_sha256") or "") != base["sha256"]:
                continue
            if _image_ok(Path(str(row.get("image_path") or ""))):
                lit = row
                break
        code = str(base.get("code") or "")
        unit_rows = [
            row
            for row in location_manifests
            if str(row.get("location_code") or "") == code
        ]
        selected_row = _selected_row(unit_rows, selections or {}, LOCATIONS_SUBDIR, code)
        if selected_row is not None and _image_ok(Path(str(selected_row.get("image_path") or ""))):
            lit = selected_row
        out[location_id] = {"base": base, "profile": profile, "lit": lit}
    return out


async def frame_gallery(session: Any, project: Any) -> dict[str, Any]:
    frames = await frame_cards(session, project)
    base = await location_cards(session, project)
    profiles = lights.load_profiles(project)
    selections = _read_selections(project)
    location_manifests = _read_manifests(project, LOCATIONS_SUBDIR)
    contexts = _location_contexts(base, profiles, location_manifests, selections)
    manifests = _read_manifests(project, FRAMES_SUBDIR)
    items: list[dict[str, Any]] = []
    ready = 0
    stale = 0
    for frame in frames:
        location_id = frame["location_id"]
        ctx = contexts.get(location_id) if location_id else None
        profile = (ctx or {}).get("profile")
        lit = (ctx or {}).get("lit")
        unit_rows = [
            row
            for row in manifests
            if str(row.get("shot_id") or "") == frame["shot_id"]
        ]
        latest = unit_rows[0] if unit_rows else None
        coherent = next(
            (
                row
                for row in unit_rows
                if profile
                and lit
                and str(row.get("profile_sha") or "") == str(profile.get("profile_sha") or "")
                and str(row.get("base_frame_sha256") or "") == frame["base_sha256"]
                and str(row.get("lit_location_sha256") or "") == str(lit.get("image_sha256") or "")
            ),
            None,
        )
        selected_row = _selected_row(unit_rows, selections, FRAMES_SUBDIR, frame["shot_id"])
        shown = selected_row or coherent or latest
        if shown is not None:
            current_ok = bool(
                profile
                and lit
                and str(shown.get("profile_sha") or "") == str(profile.get("profile_sha") or "")
                and str(shown.get("base_frame_sha256") or "") == frame["base_sha256"]
                and str(shown.get("lit_location_sha256") or "") == str(lit.get("image_sha256") or "")
            )
            if current_ok:
                state = "ready"
                ready += 1
            elif not profile:
                state = "no_profile"
            elif not lit:
                state = "no_location_light"
            else:
                state = "stale"
                stale += 1
        elif not profile:
            state = "no_profile"
        elif not lit:
            state = "no_location_light"
        else:
            state = "missing"
        error = None
        if state == "no_profile":
            error = "Нет профиля света для локации"
        elif state == "no_location_light":
            error = "Сначала перегенерируйте «Локации со светом»"
        versions = [
            _version_payload(
                row,
                active=row is shown,
                selected=row is selected_row,
                coherent=bool(
                    profile
                    and lit
                    and str(row.get("profile_sha") or "") == str(profile.get("profile_sha") or "")
                    and str(row.get("base_frame_sha256") or "") == frame["base_sha256"]
                    and str(row.get("lit_location_sha256") or "") == str(lit.get("image_sha256") or "")
                ),
            )
            for row in unit_rows
        ]
        items.append(
            {
                "shot_id": frame["shot_id"],
                "frame_number": frame["frame_number"],
                "location_id": location_id,
                "name": str((ctx or {}).get("base", {}).get("name") or location_id or ""),
                "base_preview_url": frame["base_preview_url"],
                "base_sha256": frame["base_sha256"],
                "preview_url": _url(shown["image_path"], shown.get("image_sha256")) if shown else None,
                "image_path": shown.get("image_path") if shown else None,
                "image_sha256": shown.get("image_sha256") if shown else None,
                "dimensions": shown.get("dimensions") if shown else None,
                "state": state,
                "stale": state == "stale",
                "error": error,
                "profile": {
                    "revision": int((profile or {}).get("revision") or 0),
                    "profile_sha": str((profile or {}).get("profile_sha") or ""),
                } if profile else None,
                "location_light_sha256": str((lit or {}).get("image_sha256") or ""),
                "selected": selected_row is not None,
                "version_count": len(unit_rows),
                "versions": versions,
            }
        )
    return {
        "items": items,
        "total": len(items),
        "ready": ready,
        "stale": stale,
    }


async def _render_one_frame(
    project: Any,
    *,
    frame: Mapping[str, Any],
    profile: Mapping[str, Any],
    lit_location: Mapping[str, Any],
    cfg: Mapping[str, Any],
    force: bool,
    existing: list[dict[str, Any]],
) -> dict[str, Any]:
    profile_sha = str(profile.get("profile_sha") or "")
    lit_sha = str(lit_location.get("image_sha256") or "")
    if not force:
        found = _current_frame_manifest(
            existing,
            shot_id=frame["shot_id"],
            profile_sha=profile_sha,
            frame_sha=frame["base_sha256"],
            lit_location_sha=lit_sha,
        )
        if found is not None:
            return {"made": False, "manifest": found}
    prompt = build_frame_prompt(profile)
    fingerprint = _sha_text(
        {
            "kind": "images_light",
            "shot_id": frame["shot_id"],
            "base_frame_sha256": frame["base_sha256"],
            "profile_sha": profile_sha,
            "lit_location_sha256": lit_sha,
            "prompt": prompt,
            "model_settings": cfg,
        }
    )
    root = _dir(project, FRAMES_SUBDIR)
    root.mkdir(parents=True, exist_ok=True)
    out_path = _unique_path(root / f"{_safe_name(frame['shot_id'])}-{fingerprint[:16]}.png", force=force)
    lock = _item_lock(project.id, "frame_light", frame["shot_id"])
    async with lock:
        if not force:
            current = _current_frame_manifest(
                _read_manifests(project, FRAMES_SUBDIR),
                shot_id=frame["shot_id"],
                profile_sha=profile_sha,
                frame_sha=frame["base_sha256"],
                lit_location_sha=lit_sha,
            )
            if current is not None:
                return {"made": False, "manifest": current}
        refs = [Path(frame["base_path"]), Path(str(lit_location["image_path"]))]
        info = await _generate(project, prompt=prompt, out_path=out_path, refs=refs, cfg=cfg)
        payload = {
            "kind": "images_light",
            "shot_id": frame["shot_id"],
            "frame_number": frame["frame_number"],
            "location_id": frame["location_id"],
            "location_name": str(lit_location.get("location_name") or frame["location_id"]),
            "base_path": frame["base_path"],
            "base_frame_sha256": frame["base_sha256"],
            "lit_location_path": lit_location.get("image_path"),
            "lit_location_sha256": lit_sha,
            "profile_sha": profile_sha,
            "profile_revision": int(profile.get("revision") or 0),
            "prompt": prompt,
            "refs": [str(ref) for ref in refs],
            "image_path": str(out_path),
            "image_sha256": info.get("image_sha256"),
            "dimensions": info.get("dimensions"),
            "media_settings": dict(cfg),
            "force": bool(force),
            "created_at": _now(),
        }
        manifest = out_path.with_suffix(".json")
        _write_manifest(project, FRAMES_SUBDIR, manifest, payload)
        payload["_manifest"] = str(manifest)
        await _clear_selection(project, FRAMES_SUBDIR, frame["shot_id"])
    return {"made": True, "manifest": payload}


async def render_frames_light(
    session: Any,
    project: Any,
    *,
    node_key: str,
    force: bool = False,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    frames = await frame_cards(session, project)
    if not frames:
        raise LightImageError("Нет готовых кадров: сначала нода «Картинки»")
    base = await location_cards(session, project)
    profiles = lights.load_profiles(project)
    contexts = _location_contexts(
        base, profiles, _read_manifests(project, LOCATIONS_SUBDIR), _read_selections(project)
    )
    cfg = _model_settings(project, node_key=node_key, node_type=FRAMES_NODE_TYPE)
    manifests = _read_manifests(project, FRAMES_SUBDIR)
    from app.services.img_streams import get_img_streams

    streams = get_img_streams(project)
    if streams <= 0:
        raise LightImageError("Генерация изображений отключена: img_streams=0")
    semaphore = asyncio.Semaphore(streams)
    failures: dict[str, str] = {}
    generated = reused = processed = 0
    total = len(frames)
    progress_lock = asyncio.Lock()
    await _notify_progress(on_progress, project, 0, total)

    async def report_progress() -> None:
        async with progress_lock:
            await _notify_progress(on_progress, project, processed, total)

    async def one(frame: dict[str, Any]) -> None:
        nonlocal generated, reused, processed
        try:
            location_id = frame["location_id"]
            ctx = contexts.get(location_id) if location_id else None
            profile = (ctx or {}).get("profile")
            lit = (ctx or {}).get("lit")
            if profile is None or not lights.has_profile(profile):
                failures[frame["shot_id"]] = "Нет профиля света для локации кадра"
                return
            if not lit:
                failures[frame["shot_id"]] = "Сначала перегенерируйте «Локации со светом»"
                return
            try:
                async with semaphore:
                    result = await _render_one_frame(
                        project,
                        frame=frame,
                        profile=profile,
                        lit_location=lit,
                        cfg=cfg,
                        force=force,
                        existing=manifests,
                    )
            except Exception as exc:  # noqa: BLE001
                failures[frame["shot_id"]] = str(exc)[:500]
                logger.warning(
                    "[#{}] images_light {}: {}", getattr(project, "id", "?"), frame["shot_id"], exc
                )
                return
            if result.get("made"):
                generated += 1
            else:
                reused += 1
        finally:
            processed += 1
            await report_progress()

    await asyncio.gather(*(one(frame) for frame in frames))
    if failures:
        details = "; ".join(f"{key}: {value}" for key, value in sorted(failures.items()))
        raise LightImageError(f"Не освещены кадры ({len(failures)}): {details}")
    return {"generated": generated, "reused": reused, "total": total}


async def regenerate_frame_light(
    session: Any, project: Any, *, shot_id: str, node_key: str
) -> dict[str, Any]:
    frames = await frame_cards(session, project)
    frame = next((row for row in frames if row["shot_id"] == shot_id), None)
    if frame is None:
        raise LightImageError(f"Кадр не найден или его базовое изображение не готово: {shot_id}")
    base = await location_cards(session, project)
    profiles = lights.load_profiles(project)
    contexts = _location_contexts(
        base, profiles, _read_manifests(project, LOCATIONS_SUBDIR), _read_selections(project)
    )
    ctx = contexts.get(frame["location_id"])
    profile = (ctx or {}).get("profile")
    lit = (ctx or {}).get("lit")
    if profile is None or not lights.has_profile(profile):
        raise LightImageError("Нет профиля света для локации кадра")
    if not lit:
        raise LightImageError("Сначала перегенерируйте «Локации со светом»")
    cfg = _model_settings(project, node_key=node_key, node_type=FRAMES_NODE_TYPE)
    result = await _render_one_frame(
        project,
        frame=frame,
        profile=profile,
        lit_location=lit,
        cfg=cfg,
        force=True,
        existing=[],
    )
    return {"item": result}


def active_profiles_payload(project: Any) -> dict[str, Any]:
    return lights.light_effects_view(lights.load_profiles(project))


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def current_lit_locations(project: Any) -> tuple[dict[str, Path], frozenset[str]]:
    """Current-profile lit location PNG per physical location, plus profiled ids.

    The Images node should use the reference image already relit by the light
    node. If a location has no current lit file, callers fall back to the base
    location. Cached by profiles/manifests mtime because manifests are immutable
    and keyed by content hash.
    """
    data_dir = Path(project.data_dir)
    profiles_path = lights.profiles_path(project)
    manifests_dir = _manifest_dir(project, LOCATIONS_SUBDIR)
    signature = (
        _mtime_ns(profiles_path),
        _mtime_ns(manifests_dir),
        _mtime_ns(_selections_path(project)),
    )
    key = str(data_dir.resolve())
    cached = _LIT_LOCATION_CACHE.get(key)
    if cached is not None and cached[0] == signature:
        return dict(cached[1]), cached[2]

    profiles = lights.load_profiles(project)
    profiled: dict[str, str] = {}
    for location_id in (profiles.get("locations") or {}):
        profile = lights.profile_for(profiles, str(location_id))
        if lights.has_profile(profile):
            profiled[str(location_id)] = str((profile or {}).get("profile_sha") or "")
    lit: dict[str, Path] = {}
    manifests = _read_manifests(project, LOCATIONS_SUBDIR)
    selections = _read_selections(project)
    if profiled and selections[LOCATIONS_SUBDIR]:
        by_filename = {
            Path(str(row.get("_manifest") or "")).name: row for row in manifests
        }
        for code, filename in selections[LOCATIONS_SUBDIR].items():
            row = by_filename.get(filename)
            if row is None or str(row.get("location_code") or "") != str(code):
                continue
            location_id = str(row.get("location_id") or "")
            if location_id not in profiled or location_id in lit:
                continue
            path = Path(str(row.get("image_path") or ""))
            if _image_ok(path):
                lit[location_id] = path
    if profiled:
        for row in manifests:
            location_id = str(row.get("location_id") or "")
            if location_id not in profiled or location_id in lit:
                continue
            if str(row.get("profile_sha") or "") != profiled[location_id]:
                continue
            path = Path(str(row.get("image_path") or ""))
            if _image_ok(path):
                lit[location_id] = path
    profiled_ids = frozenset(profiled)
    _LIT_LOCATION_CACHE[key] = (signature, lit, profiled_ids)
    return dict(lit), profiled_ids


__all__ = [
    "FRAMES_NODE_TYPE",
    "LOCATIONS_NODE_TYPE",
    "LightImageError",
    "active_profiles_payload",
    "frame_cards",
    "frame_gallery",
    "location_cards",
    "location_gallery",
    "regenerate_frame_light",
    "regenerate_location_light",
    "render_frames_light",
    "render_locations_light",
    "select_light_version",
]
