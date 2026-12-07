"""Node-local location card actions; accepted passports and camera views are read-only."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.models import Artifact, ArtifactKind
from app.services.plan_cinema import background_reference as reference

_ACTION_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


class CardNotFoundError(LookupError):
    pass


class CardBusyError(RuntimeError):
    pass


class CardGenerationError(RuntimeError):
    pass


def apply_card_overlay(project: Any, accepted: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    meta = getattr(project, "meta", None) or {}
    overrides = meta.get("location_card_overrides") or {}
    hidden = set(meta.get("location_card_hidden") or [])
    cards = {code: dict(attrs) for code, attrs in accepted.items()}
    for code, card in (meta.get("location_local_cards") or {}).items():
        cards[code] = {"id": code, "location_code": code, "location_id": card["location_id"],
                       "source_key": card["source_key"], "background_plan_version": 2, "_location_local": True,
                       "место": card.get("name") or code, "описание": card.get("description") or "",
                       "промт": card.get("prompt") or ""}
    for code, attrs in cards.items():
        override = dict(overrides.get(code) or {})
        attrs["_location_override"] = override
        if "name" in override:
            attrs["место"] = override["name"]
        if "description" in override:
            attrs["описание"] = override["description"]
    return {code: attrs for code, attrs in cards.items() if code not in hidden}


def card_spec(project: Any, attrs: dict[str, Any], media: dict[str, Any]) -> dict[str, Any]:
    from app.services.plan_cinema import locations_render as locations
    from app.services.plan_cinema.location_reference_policy import (
        DEFAULT_VIEW_ORIENTATIONS,
        LOCATION_REFERENCE_CONTRACT,
        LOCATION_REFERENCE_LAYOUT,
        build_location_prompt,
    )

    override = attrs.get("_location_override") or {}
    if attrs.get("_location_local"):
        code = attrs["location_code"]
        passport = {"id": attrs["location_id"], "name": attrs.get("место") or code,
                    "description": attrs.get("описание") or ""}
        card = attrs.get("промт") or passport["description"] or passport["name"]
        spec = {"version": 2, "reference_contract": LOCATION_REFERENCE_CONTRACT,
                "location_code": code, "location_id": attrs["location_id"], "source_key": attrs["source_key"],
                "passport": passport, "passport_sha256": hashlib.sha256(reference._json(passport).encode()).hexdigest(),
                "canonical_en_card": card, "style": "", "style_block": "", "media": dict(media),
                "prompt": build_location_prompt(passport, card), "layout": LOCATION_REFERENCE_LAYOUT,
                "render_contract": LOCATION_REFERENCE_CONTRACT, "view_orientations": dict(DEFAULT_VIEW_ORIENTATIONS)}
        root = Path(project.data_dir) / "backgrounds/topdown"
        spec.update(path=root / f"{code}.png", manifest=root / f"{code}.json")
        if attrs.get("промт"):
            spec["prompt"] = attrs["промт"]
            spec["view_orientations"] = {}
    else:
        # Retain accepted passport uniqueness / IDs / source checks, not old image policy.
        spec = reference.reference_spec(project, attrs, media_settings=media)
    if "prompt" in override:
        spec["prompt"] = override["prompt"]
        spec["view_orientations"] = {}
    elif "description" in override and override["description"]:
        spec["prompt"] += "\n\nLOCATION NODE CHARACTERISTICS:\n" + override["description"]
    spec = locations.apply_sheet_contract(spec, attrs)
    spec["topdown_prompt_sha256"] = hashlib.sha256(spec["prompt"].encode()).hexdigest()
    return spec


async def card_item(session: Any, project: Any, code: str) -> dict[str, Any]:
    from app.services.plan_cinema import locations_render as locations

    for item in (await locations.gallery(session, project))["items"]:
        if item["code"] == code:
            return item
    raise CardNotFoundError("Карточка локации не найдена")


async def _attrs(session: Any, project: Any, code: str) -> dict[str, Any]:
    from app.services.plan_cinema.locations_render import load_locations

    cards = await load_locations(session, project)
    if code not in cards:
        raise CardNotFoundError("Карточка локации не найдена")
    return cards[code]


def _lock(project: Any, code: str) -> asyncio.Lock:
    lock = _ACTION_LOCKS.setdefault((project.id, code), asyncio.Lock())
    if lock.locked():
        raise CardBusyError("С этой карточкой уже выполняется действие")
    return lock


async def create_card(session: Any, project: Any, fields: dict[str, Any]) -> dict[str, Any]:
    from app.services.plan_cinema.locations_render import _latest_meta

    meta = await _latest_meta(session, project)
    code = "local_" + uuid.uuid4().hex[:12]
    cards = dict(meta.get("location_local_cards") or {})
    cards[code] = {"name": fields.get("name") or "Новая локация", "description": fields.get("description") or "",
                   "prompt": fields.get("prompt") or "", "location_id": "location-node-" + uuid.uuid4().hex,
                   "source_key": "location-node:" + code}
    meta["location_local_cards"] = cards
    project.meta = meta
    await session.commit()
    return await card_item(session, project, code)


async def edit_card(session: Any, project: Any, code: str, fields: dict[str, Any]) -> dict[str, Any]:
    from app.services.plan_cinema.locations_render import _latest_meta

    async with _lock(project, code):
        await _attrs(session, project, code)
        meta = await _latest_meta(session, project)
        overrides = copy.deepcopy(meta.get("location_card_overrides") or {})
        overrides[code] = {**overrides.get(code, {}), **{key: value for key, value in fields.items()
                                                       if key in {"name", "description", "prompt"} and value is not None}}
        meta["location_card_overrides"] = overrides
        project.meta = meta
        await session.commit()
        return await card_item(session, project, code)


async def _archive_selection(session: Any, project: Any, meta: dict[str, Any], code: str) -> None:
    from app.services.plan_cinema.locations_render import _now

    previous = (meta.get("published_location_references") or {}).get(code)
    if previous:
        history = list(meta.get("location_reference_history") or [])
        history.append({"code": code, "archived_at": _now(), "reference": copy.deepcopy(previous)})
        meta["location_reference_history"] = history
    with session.no_autoflush:
        artifacts = (await session.execute(select(Artifact).where(
            Artifact.project_id == project.id, Artifact.kind == ArtifactKind.location_reference,
        ))).scalars().all()
    for artifact in artifacts:
        info = artifact.meta or {}
        if info.get("location_code") == code or (previous and artifact.path == previous.get("path")):
            artifact.meta = {**info, "archived": True, "archived_at": _now()}


async def _progress(
    session: Any, project: Any, code: str, run_id: str, state: str, *, error: str | None = None,
    publication: dict[str, Any] | None = None,
) -> None:
    from app.services.plan_cinema.locations_render import _latest_meta, _now

    meta = await _latest_meta(session, project)
    progress = copy.deepcopy(meta.get("location_render_progress") or {})
    rows = dict(progress.get("items") or {})
    row = dict(rows.get(code) or {})
    if state == "running":
        row = {"started_at": _now(), "completed_at": None}
    row.update(code=code, run_id=run_id, state=state, error=error, updated_at=_now())
    if state != "running":
        row["completed_at"] = _now()
    rows[code] = row
    progress.update(items=rows, updated_at=_now(), run_id=run_id)
    progress["state"] = "running" if any(item.get("state") == "running" for item in rows.values()) else (
        "error" if any(item.get("state") == "error" for item in rows.values()) else "ready")
    if progress["state"] != "running":
        progress["completed_at"] = _now()
    failures = copy.deepcopy(meta.get("location_render_failures") or {})
    errors = dict(failures.get("errors") or {})
    errors.pop(code, None)
    if error:
        errors[code] = error
    if errors:
        failures.update(codes=sorted(errors), errors=errors)
        meta["location_render_failures"] = failures
    else:
        meta.pop("location_render_failures", None)
    if publication:
        # Archive the previous selection, not the newly inserted pending row.
        await _archive_selection(session, project, meta, code)
        published = dict(meta.get("published_location_references") or {})
        published[code] = publication
        meta["published_location_references"] = published
        for artifact in session.new:
            if isinstance(artifact, Artifact) and artifact.path == publication.get("path"):
                artifact.meta = {**(artifact.meta or {}), "archived": False}
    meta["location_render_progress"] = progress
    project.meta = meta
    await session.commit()


async def regenerate_card(session: Any, project: Any, code: str) -> dict[str, Any]:
    from app.services.plan_cinema import locations_render as locations

    async with _lock(project, code):
        attrs = await _attrs(session, project, code)
        spec = locations.location_spec(project, attrs)
        if not spec["prompt"].strip():
            raise ValueError("Сначала заполни промпт локации")
        run_id = uuid.uuid4().hex
        await _progress(session, project, code, run_id, "running")
        try:
            await locations._render_location(session, project, spec, retry_run=run_id, force=True)
        except Exception as exc:
            await _progress(session, project, code, run_id, "error", error=str(exc)[:1000])
            raise CardGenerationError(str(exc)) from exc
        publication = project.meta["published_location_references"][code]
        await _progress(session, project, code, run_id, "ready", publication=publication)
        return await card_item(session, project, code)


async def upload_card_image(session: Any, project: Any, code: str, content: bytes) -> dict[str, Any]:
    from PIL import Image

    from app.services.plan_cinema import locations_render as locations
    from app.services.plan_cinema.location_artifacts import record_location_artifact

    async with _lock(project, code):
        attrs = await _attrs(session, project, code)
        spec = locations.location_spec(project, attrs)
        key = hashlib.sha256((spec["fingerprint"] + uuid.uuid4().hex).encode()).hexdigest()
        root = spec["path"].parent
        root.mkdir(parents=True, exist_ok=True)
        path = root / f"{code}-{key[:16]}.png"
        manifest = path.with_suffix(".json")
        with Image.open(BytesIO(content)) as image:
            image.load()
            if image.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}:
                image = image.convert("RGB")
            with path.open("xb") as output:
                if image.format == "PNG":
                    output.write(content)
                else:
                    image.save(output, format="PNG")
            dimensions = list(image.size)
        record = {name: value for name, value in spec.items() if name not in {"path", "manifest"}}
        record.update(key=key, image_path=str(path), dimensions=dimensions, uploaded=True,
                      image_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                      purpose="canonical_location_topdown_sample")
        with manifest.open("x", encoding="utf-8") as output:
            json.dump(record, output, ensure_ascii=False, indent=2)
        info = locations._manifest_info(spec, manifest)
        if info is None:
            raise ValueError("Не удалось прочитать manifest загруженной локации")
        await record_location_artifact(session, project, code=f"{code}-location-{key[:16]}", path=path,
            extra={"location_code": code, "location_id": spec["location_id"], "source_key": spec["source_key"],
                   "manifest": str(manifest), "uploaded": True, "prompt": spec["prompt"],
                   "fingerprint": spec["fingerprint"], "reference_key": key, "image_sha256": info["sha256"],
                   "media_settings": spec["media"], "purpose": record["purpose"],
                   "layout": spec.get("layout"),
                   "sheet_code": spec.get("sheet_code"), "sheet_panels": spec.get("sheet_panels") or [],
                   "source_view_ids": spec.get("source_view_ids") or [],
                   "render_contract": spec.get("render_contract"),
                   "prompt_chars": spec.get("prompt_chars"), "trimmed": spec.get("trimmed"),
                   "prompt_trim": spec.get("prompt_trim") or {}})
        locations._publish(project, spec, info)
        await _progress(session, project, code, uuid.uuid4().hex, "ready",
                        publication=project.meta["published_location_references"][code])
        return await card_item(session, project, code)


async def delete_card(session: Any, project: Any, code: str) -> None:
    from app.services.plan_cinema.locations_render import _latest_meta

    async with _lock(project, code):
        await _attrs(session, project, code)
        meta = await _latest_meta(session, project)
        await _archive_selection(session, project, meta, code)
        meta["location_card_hidden"] = sorted(set(meta.get("location_card_hidden") or []) | {code})
        published = dict(meta.get("published_location_references") or {})
        published.pop(code, None)
        meta["published_location_references"] = published
        project.meta = meta
        await session.commit()
