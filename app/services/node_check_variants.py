"""Immutable checked images and explicit publication of a selected node variant."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import select

from app.models import Artifact, Frame

KINDS = {"locations": "location_reference", "heroes": "hero_reference", "items": "item_reference",
         "backgrounds": "background_reference", "frames": "scene_image"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(path: Path, *, unit_key: str, cycle: int = 0) -> dict[str, Any]:
    """Copy before any paid generation/check; never reuse a mutable image path."""
    digest = sha256(path)
    folder = path.parent / "history" / "node-check" / re.sub(r"[^\w.-]", "_", unit_key)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{digest}{path.suffix.lower()}"
    if not target.exists():
        # Exclusive creation also protects a snapshot from concurrent notifications.
        try:
            with target.open("xb") as out:
                out.write(path.read_bytes())
        except FileExistsError:
            pass
    if sha256(target) != digest:
        raise RuntimeError("архив картинки повреждён или исходник изменился при копировании")
    return {"id": digest, "image_sha256": digest, "path": str(target.resolve()),
            "original_path": str(path.resolve()), "cycle": cycle}


def rank(variant: dict[str, Any], thresholds: dict[str, float]) -> tuple:
    scores = {item["id"]: item["score"] for item in variant.get("mechanic_scores") or []}
    if variant.get("analysis_error") or any(key not in scores for key in thresholds):
        return (-1, -len(thresholds), -1, -1)
    failed = sum(scores[key] < value for key, value in thresholds.items())
    values = [scores[key] for key in thresholds]
    average = sum(values) / len(values) if values else float(variant.get("score_percent") or 0)
    return (int(failed == 0), -failed, average, min(values, default=average))


def add_evaluation(state: dict[str, Any], entry: dict[str, Any], thresholds: dict[str, float]) -> dict[str, Any]:
    variants = copy.deepcopy(state.get("variants") or [])
    if entry.get("variant_id"):
        variant = next((v for v in variants if v["id"] == entry["variant_id"]), None)
        if variant is None:
            variant = {"id": entry["variant_id"], "path": entry["image_path"],
                       "original_path": entry["original_path"], "image_sha256": entry["image_sha256"]}
            variants.append(variant)
        variant.update(copy.deepcopy({k: v for k, v in entry.items() if k not in {"history", "variants"}}))
        # Each check is immutable even when the same image is checked again.
        variant.setdefault("evaluations", []).append(copy.deepcopy(entry))
        state["selected_variant_id"] = variant["id"]
    state["variants"] = variants
    eligible = [v for v in variants if v.get("checked_at") and not v.get("analysis_error")]
    state["best_variant_id"] = max(eligible, key=lambda v: rank(v, thresholds))["id"] if eligible else None
    return state


def payload(state: dict[str, Any]) -> dict[str, Any]:
    selected, best = state.get("selected_variant_id"), state.get("best_variant_id")
    return {"variants": [{**copy.deepcopy(v), "image_url": f"/api/files?path={quote(v['path'], safe='')}",
                          "selected": v["id"] == selected, "best": v["id"] == best}
                         for v in state.get("variants") or []],
            "selected_variant_id": selected, "best_variant_id": best,
            "recommended_variant_id": state.get("recommended_variant_id"),
            "needs_variant_approval": bool(state.get("needs_variant_approval"))}


async def capture_context(session, project, scope: str, unit_key: str, variant: dict[str, Any]) -> None:
    """Retain metadata needed to restore publication, not just the display image."""
    from app.services.node_sheet_check import _artifact_meta, item_artifact_code

    code = unit_key.split(":", 1)[1]
    rows = (await session.execute(select(Artifact).where(
        Artifact.project_id == project.id, Artifact.kind == KINDS[scope]).order_by(Artifact.id))).scalars().all()
    matches = []
    for art in rows:
        meta = _artifact_meta(art)
        ident = (item_artifact_code(art) if scope == "items" else
                 str(meta.get("location_code") if scope == "locations" else
                     meta.get("excel_id") if scope == "heroes" else meta.get("background") or ""))
        same_path = Path(str(art.path or "")).resolve() == Path(variant["original_path"])
        if same_path or (scope != "frames" and ident == code):
            matches.append(art)
    if matches:
        art = matches[-1]
        variant["artifact_meta"] = copy.deepcopy(art.meta or {})
        variant["artifact_id"] = art.id
    if scope == "locations":
        publication = copy.deepcopy(((project.meta or {}).get("published_location_references") or {}).get(code))
        if publication:
            manifest = Path(str(publication.get("manifest") or ""))
            if manifest.is_file():
                record = json.loads(manifest.read_text(encoding="utf-8"))
                record.update(image_path=variant["path"], image_sha256=variant["image_sha256"])
                saved = Path(variant["path"]).with_suffix(".json")
                if not saved.exists():
                    saved.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
                publication.update(path=variant["path"], manifest=str(saved), sha256=variant["image_sha256"])
                variant["publication"] = publication


async def select_variant(session, project, scope: str, unit_key: str, variant_id: str, approve: bool) -> dict:
    from app.services.node_sheet_check import _write_scope, is_running, read_scope_state

    if is_running(project.id, scope):
        raise ValueError("дождись завершения проверки перед выбором варианта")
    state = copy.deepcopy(read_scope_state(project, scope)["units"].get(unit_key) or {})
    variant = next((v for v in state.get("variants") or [] if v["id"] == variant_id), None)
    if variant is None:
        raise ValueError("вариант этой единицы не найден")
    if approve:
        await activate(session, project, scope, unit_key, state, variant)
    else:
        state["recommended_variant_id"] = variant_id
        state["needs_variant_approval"] = True
    _write_scope(project, scope, units={unit_key: state})
    return {"unit_key": unit_key, **payload(state), "verdict": state.get("verdict")}


async def activate(session, project, scope: str, unit_key: str, state: dict, variant: dict) -> None:
    """Publish image bytes to every consumer's canonical path and active artifact."""
    source = Path(variant["path"])
    if not source.is_file() or sha256(source) != variant["image_sha256"]:
        raise ValueError("файл варианта отсутствует или изменён")
    code = unit_key.split(":", 1)[1]
    target = Path(variant["original_path"])
    from app.services.image_history import archive_file

    # Keep the currently used file before manual restoration too.
    if target.is_file() and sha256(target) != variant["image_sha256"]:
        snapshot(target, unit_key=unit_key)
        archive_file(project, scope, unit_key, target, archived_reason="before_restore")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.resolve() != source.resolve():
        shutil.copy2(source, target)
    rows = (await session.execute(select(Artifact).where(
        Artifact.project_id == project.id, Artifact.kind == KINDS[scope]).order_by(Artifact.id))).scalars().all()
    active_id = variant.get("artifact_id")
    # Latest canonical artifact is the one consumed by renderers. Restore its source metadata.
    matches = [a for a in rows if a.id == active_id or str(a.path) == str(target)]
    if scope == "frames":
        number, _, shot = code.partition("-")
        frame = (await session.execute(select(Frame).where(
            Frame.project_id == project.id, Frame.number == int(number)))).scalar_one_or_none()
        frame_matches = [a for a in rows if shot and (a.meta or {}).get("shot_id") == shot] if shot else [
            a for a in rows if frame and a.frame_id == frame.id]
        matches = list({a.id: a for a in [*matches, *frame_matches]}.values())
        if re.fullmatch(r"S\d+-K\d+", shot):
            from app.services.plan_cinema.shots_render import shot_path
            canonical = shot_path(project, shot)
            canonical.parent.mkdir(parents=True, exist_ok=True)
            if canonical.resolve() != target.resolve():
                if canonical.is_file() and sha256(canonical) != variant["image_sha256"]:
                    snapshot(canonical, unit_key=unit_key)
                    archive_file(project, scope, unit_key, canonical, archived_reason="before_restore")
                shutil.copy2(source, canonical)
            target = canonical
    else:
        from app.services.node_sheet_check import item_artifact_code
        for art in rows:
            info = art.meta or {}
            ident = (item_artifact_code(art) if scope == "items" else str(
                info.get("location_code") if scope == "locations" else
                info.get("excel_id") if scope == "heroes" else info.get("background") or ""))
            if ident == code and art not in matches:
                matches.append(art)
        canonical_path = (Path(project.data_dir) / "characters" / f"{code}.png" if scope == "heroes" else
                          Path(project.data_dir) / "backgrounds" / f"{code}.png" if scope == "backgrounds" else None)
        if canonical_path is not None and canonical_path.resolve() != target.resolve():
            if canonical_path.is_file() and sha256(canonical_path) != variant["image_sha256"]:
                snapshot(canonical_path, unit_key=unit_key)
                archive_file(project, scope, unit_key, canonical_path, archived_reason="before_restore")
            canonical_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, canonical_path)
    if matches:
        active = max(matches, key=lambda a: a.id)
        active.path = str(target)
        active.meta = {**(variant.get("artifact_meta") or active.meta or {}), "node_check_variant_id": variant["id"]}
    if scope == "locations" and variant.get("publication"):
        meta = dict(project.meta or {})
        published = dict(meta.get("published_location_references") or {})
        published[code] = copy.deepcopy(variant["publication"])
        meta["published_location_references"] = published
        project.meta = meta
    state["selected_variant_id"] = variant["id"]
    state["needs_variant_approval"] = False
    for key in ("verdict", "score", "score_percent", "mechanic_scores", "problems", "prompt_match", "checked_at", "analysis_error"):
        state[key] = copy.deepcopy(variant.get(key))
    state["regen_prompt"] = None
