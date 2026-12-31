"""Выбор любой прошлой версии картинки из истории как текущей."""
from __future__ import annotations

import copy
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.models import Artifact, ArtifactKind
from app.services.image_history import (
    KINDS,
    UPLOAD_KEYS,
    archive_artifact,
    archive_current,
    artifact_code,
    sha256_file,
    source_from_artifact_meta,
    upload_fields_from_meta,
    utc_now,
)

_CHECK_KEYS = {
    "verdict",
    "score",
    "score_percent",
    "mechanic_scores",
    "checked_at",
    "node_check_variant_id",
    "node_check_regen",
}


def _kind(scope: str) -> Any:
    return getattr(ArtifactKind, KINDS[scope])


async def _unit_artifacts(session: Any, project: Any, scope: str, code: str) -> list[Artifact]:
    kind = _kind(scope)
    rows = (
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.project_id == project.id, Artifact.kind == kind)
                .order_by(Artifact.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return [art for art in rows if artifact_code(scope, art.meta or {}, art.path) == code]


def _clean_meta(
    current_meta: dict[str, Any],
    selected_sidecar: dict[str, Any],
) -> dict[str, Any]:
    selected_artifact_meta = dict(selected_sidecar.get("artifact_meta") or {})
    merged = {**selected_artifact_meta, **current_meta}
    for key in _CHECK_KEYS:
        merged.pop(key, None)
    merged.pop("archived", None)
    source = source_from_artifact_meta(selected_sidecar)
    merged["source"] = source
    for key in UPLOAD_KEYS:
        merged.pop(key, None)
    if source == "upload":
        merged.update(upload_fields_from_meta(selected_sidecar))
        merged.update(upload_fields_from_meta(selected_artifact_meta))
    merged["restored_at"] = utc_now()
    merged["restored_from"] = str(selected_sidecar.get("original_path") or selected_sidecar.get("path") or "")
    return merged


def _ensure_identity(scope: str, code: str, meta: dict[str, Any]) -> None:
    if scope == "items":
        match = re.fullmatch(r"predmet(\d+)", code)
        if match:
            meta.setdefault("item_index", int(match.group(1)))
            meta.setdefault("item_id", code)
        meta.setdefault("description", code)
    elif scope == "heroes":
        meta.setdefault("hero_code", code)
    elif scope == "backgrounds":
        meta.setdefault("background", code)
    elif scope == "locations":
        meta.setdefault("location_code", code)
    elif scope == "frames":
        number, _, shot = code.partition("-")
        try:
            meta.setdefault("frame_number", int(number))
        except ValueError:
            meta.setdefault("frame_code", code)
        if shot:
            meta.setdefault("shot_id", shot)


def _canonical_target(project: Any, scope: str, code: str) -> Path:
    if scope == "heroes":
        return Path(project.data_dir) / "characters" / f"{code}.png"
    if scope == "backgrounds":
        return Path(project.data_dir) / "backgrounds" / f"{code}.png"
    if scope == "items":
        return Path(project.data_dir) / "items" / f"{code}.png"
    return Path(project.data_dir) / "image_history" / "restored" / scope / f"{code}.png"


async def _find_selected(
    session: Any,
    project: Any,
    scope: str,
    code: str,
    unit_key: str,
    image_sha256: str | None,
    path: str | None,
) -> dict[str, Any]:
    from app.services.image_history import scan_archived

    wanted_path = str(Path(path).resolve()) if path else ""
    for entry in scan_archived(project, scope, unit_key):
        resolved = str(Path(entry["path"]).resolve())
        if (image_sha256 and entry["sha256"] == image_sha256) or (wanted_path and resolved == wanted_path):
            sidecar = entry["meta"]
            return {
                "path": resolved,
                "sha256": entry["sha256"],
                "meta": sidecar,
                "original_path": sidecar.get("original_path") or str(entry["path"]),
            }
    for art in await _unit_artifacts(session, project, scope, code):
        raw = str(art.path or "").strip()
        if not raw:
            continue
        file_path = Path(raw)
        resolved = str(file_path.resolve())
        if wanted_path and resolved != wanted_path:
            continue
        if not file_path.is_file():
            continue
        digest = sha256_file(file_path)
        if image_sha256 and digest != image_sha256:
            continue
        meta = dict(art.meta or {})
        sidecar = {
            **copy.deepcopy(meta),
            "source": source_from_artifact_meta(meta),
            "artifact_meta": copy.deepcopy(meta),
            **upload_fields_from_meta(meta),
            "original_path": resolved,
            "sha256": digest,
            "path": resolved,
        }
        return {
            "path": resolved,
            "sha256": digest,
            "meta": sidecar,
            "original_path": resolved,
        }
    from app.services.node_sheet_check import read_scope_state

    state = read_scope_state(project, scope)
    unit_state = (state.get("units") or {}).get(unit_key) or {}
    for variant in unit_state.get("variants") or []:
        raw = str(variant.get("path") or "").strip()
        if not raw:
            continue
        file_path = Path(raw)
        resolved = str(file_path.resolve())
        if wanted_path and resolved != wanted_path:
            continue
        if not file_path.is_file():
            continue
        digest = sha256_file(file_path)
        if image_sha256 and digest != image_sha256:
            continue
        meta = dict(variant.get("artifact_meta") or {})
        sidecar = {
            **copy.deepcopy(meta),
            "source": "node_check",
            "artifact_meta": copy.deepcopy(meta),
            "original_path": str(variant.get("original_path") or resolved),
            "sha256": digest,
        }
        return {
            "path": resolved,
            "sha256": digest,
            "meta": sidecar,
            "original_path": str(variant.get("original_path") or resolved),
        }
    if wanted_path:
        legacy = Path(wanted_path)
        artifacts = await _unit_artifacts(session, project, scope, code)
        folders = {
            (Path(art.path).parent / "history").resolve()
            for art in artifacts
            if art.path
        }
        if (
            legacy.is_file()
            and legacy.resolve().parent in folders
            and any(
                art.path and legacy.name.startswith(f"{Path(art.path).stem}-")
                for art in artifacts
            )
        ):
            digest = sha256_file(legacy)
            if not image_sha256 or digest == image_sha256:
                sidecar_file = legacy.with_suffix(".json")
                record: dict[str, Any] = {}
                if sidecar_file.is_file():
                    try:
                        loaded = json.loads(sidecar_file.read_text(encoding="utf-8"))
                        record = loaded if isinstance(loaded, dict) else {}
                    except (OSError, ValueError):
                        record = {}
                prompt = str(record.get("prompt") or "")
                latest = artifacts[0] if artifacts else None
                sidecar = {
                    "source": "legacy",
                    "artifact_meta": {"prompt": prompt},
                    "prompt": prompt,
                    "original_path": str(latest.path) if latest is not None and latest.path else str(legacy),
                    "sha256": digest,
                }
                return {
                    "path": str(legacy.resolve()),
                    "sha256": digest,
                    "meta": sidecar,
                    "original_path": sidecar["original_path"],
                }
    raise ValueError("эта версия не найдена в истории выбранной единицы")


def _write_manifest(
    project: Any,
    code: str,
    target: Path,
    digest: str,
) -> None:
    meta = dict(getattr(project, "meta", None) or {})
    published = dict(meta.get("published_location_references") or {})
    publication = dict(published.get(code) or {})
    if not publication:
        return
    manifest_path = Path(str(publication.get("manifest") or ""))
    if manifest_path.is_file():
        try:
            record = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        if not isinstance(record, dict):
            record = {}
        record.update(
            image_path=str(target),
            image_sha256=digest,
            image_sha256_selected=digest,
        )
        tmp = manifest_path.with_name(f".{manifest_path.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, manifest_path)
        finally:
            tmp.unlink(missing_ok=True)
    publication.update(path=str(target), sha256=digest, manifest=str(manifest_path))
    published[code] = publication
    meta["published_location_references"] = published
    project.meta = meta


async def restore_version(
    session: Any,
    project: Any,
    scope: str,
    unit_key: str,
    image_sha256: str | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    """Сделать выбранную прошлую версию текущей, сохранив текущую в архив.

    Промт и описание берутся из текущего артефакта: замена картинки не должна
    откатывать текст. Паспорт выбранной загрузки, наоборот, переносится.
    """
    if scope not in KINDS:
        raise ValueError(f"неизвестная нода изображений: {scope}")
    prefix = unit_key.split(":", 1)[0]
    if prefix != {"locations": "loc", "heroes": "hero", "items": "item", "backgrounds": "bg", "frames": "frame"}[scope]:
        raise ValueError("unit_key не относится к выбранной ноде")
    code = unit_key.split(":", 1)[1]
    selected = await _find_selected(session, project, scope, code, unit_key, image_sha256, path)
    source = Path(selected["path"])
    digest = selected["sha256"]
    if not source.is_file() or sha256_file(source) != digest:
        raise ValueError("выбранная версия повреждена или изменилась")
    artifacts = await _unit_artifacts(session, project, scope, code)
    latest = artifacts[0] if artifacts else None
    target: Path | None = None
    if scope == "locations":
        published = (getattr(project, "meta", None) or {}).get("published_location_references") or {}
        image_info = published.get(code) or {}
        if image_info.get("path"):
            target = Path(image_info["path"])
    if target is None and latest is not None and latest.path:
        target = Path(latest.path)
    if target is None and selected.get("original_path"):
        target = Path(str(selected["original_path"]))
    if target is None:
        target = _canonical_target(project, scope, code)
    if target.is_file() and sha256_file(target) == digest:
        return {
            "scope": scope,
            "unit_key": unit_key,
            "path": str(target),
            "image_sha256": digest,
            "artifact_id": getattr(latest, "id", None),
            "source": source_from_artifact_meta(selected["meta"]),
            "upload": upload_fields_from_meta(selected["meta"]),
            "active": True,
            "unchanged": True,
        }

    await archive_current(
        session,
        project,
        scope,
        unit_key,
        target,
        archived_reason="before_restore",
    )
    if latest is not None and latest.path and Path(latest.path).resolve() != target.resolve():
        archive_artifact(project, scope, unit_key, latest, archived_reason="before_restore")

    current_meta = dict(getattr(latest, "meta", None) or {}) if latest is not None else {}
    merged = _clean_meta(current_meta, selected["meta"])
    merged["image_sha256"] = digest
    _ensure_identity(scope, code, merged)

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(source.read_bytes())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)

    from app.models import ArtifactKind

    active = latest
    if scope == "locations":
        by_path = next(
            (art for art in artifacts if art.path and Path(art.path).resolve() == target.resolve()),
            None,
        )
        active = by_path or latest
    if active is not None:
        active.path = str(target)
        active.meta = merged
        active_art = active
    else:
        active_art = Artifact(
            project_id=project.id,
            kind=getattr(ArtifactKind, KINDS[scope]),
            uuid=uuid.uuid4().hex,
            path=str(target),
            storage_key="",
            meta=merged,
        )
        session.add(active_art)
    await session.flush()

    if scope == "locations":
        _write_manifest(project, code, target, digest)
    if scope == "items":
        from app.orchestrator.steps.generate_items import _publish_item_aliases

        try:
            await _publish_item_aliases(session, project)
        except Exception:  # noqa: BLE001
            pass
    return {
        "scope": scope,
        "unit_key": unit_key,
        "path": str(target),
        "image_sha256": digest,
        "artifact_id": active_art.id,
        "source": merged.get("source"),
        "upload": upload_fields_from_meta(merged),
        "active": True,
        "unchanged": False,
    }
