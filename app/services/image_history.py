"""Единая история картинок для всех нод генерации изображений.

Старые версии раньше терялись: ``_wipe_*`` удаляли артефакты и файлы, а фоны,
кадры и excel-герои перезаписывали один и тот же путь. Теперь перед такой
операцией байты сохраняются в ``data_dir/image_history/<scope>/<unit>/<sha>``
рядом с JSON-паспортом. Паспорт хранит источник, время исходной картинки,
исходный путь и данные загрузки (имя файла, sha, request_id).
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import threading
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT_DIR = "image_history"
KINDS = {
    "locations": "location_reference",
    "heroes": "hero_reference",
    "items": "item_reference",
    "backgrounds": "background_reference",
    "frames": "scene_image",
}
PREFIX = {
    "locations": "loc",
    "heroes": "hero",
    "items": "item",
    "backgrounds": "bg",
    "frames": "frame",
}
SCOPE_BY_PREFIX = {prefix: scope for scope, prefix in PREFIX.items()}
UPLOAD_KEYS = (
    "upload_id",
    "request_id",
    "upload_original_filename",
    "upload_content_type",
    "upload_original_sha256",
    "uploaded_at",
    "uploaded_by",
)
_SOURCE_RANK = {"upload": 5, "node_check": 4, "generation": 3, "legacy": 2, "unknown": 1}
_UNIT_LOCKS: dict[tuple[int, str, str], asyncio.Lock] = {}
_SIDECAR_LOCK = threading.Lock()
_SAFE_UNIT = re.compile(r"[^\w.-]+", re.UNICODE)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _iso(value: Any) -> str | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="seconds")
    return str(value)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scope_for_unit(unit_key: str) -> str | None:
    prefix, sep, _ = str(unit_key or "").partition(":")
    return SCOPE_BY_PREFIX.get(prefix) if sep else None


def unit_code(unit_key: str) -> str:
    """``item:predmet1`` → ``predmet1``; префикс не нужен внутри ноды."""
    return str(unit_key or "").split(":", 1)[-1]


def _safe_unit(unit_key: str) -> str:
    return _SAFE_UNIT.sub("_", str(unit_key or "unit"))[:180] or "unit"


def unit_lock(project_id: int, scope: str, unit_key: str) -> asyncio.Lock:
    """Один писатель на единицу: региен/загрузка/выбор не перетирают друг друга."""
    key = (int(project_id), scope, unit_key)
    lock = _UNIT_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _UNIT_LOCKS[key] = lock
    return lock


def _scope_root(project: Any, scope: str) -> Path:
    return Path(project.data_dir) / ROOT_DIR / scope


def source_from_artifact_meta(meta: dict[str, Any] | None) -> str:
    """Как появилась картинка: загрузка, проверка или генерация."""
    meta = meta or {}
    raw = str(meta.get("source") or "").strip().lower()
    if (
        any(meta.get(key) for key in UPLOAD_KEYS)
        or meta.get("uploaded") is True
        or raw in {"manual", "upload"}
    ):
        return "upload"
    if meta.get("node_check_variant_id") or meta.get("node_check_regen") or "node_check" in raw:
        return "node_check"
    if raw:
        return "generation"
    return "generation"


def upload_fields_from_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    meta = meta or {}
    return {
        key: copy.deepcopy(meta[key])
        for key in (*UPLOAD_KEYS, "image_sha256")
        if meta.get(key) not in (None, "", [], {})
    }


def upload_metadata(
    filename: str | None,
    *,
    content_type: str | None = None,
    original_bytes: bytes | None = None,
    stored_sha: str | None = None,
    operator: str = "owner",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Паспорт одной загрузки. request_id — единый id запроса и версии."""
    request_id = request_id or uuid.uuid4().hex
    payload: dict[str, Any] = {
        "source": "upload",
        "upload_id": request_id,
        "request_id": request_id,
        "upload_original_filename": Path(filename or "").name,
        "upload_content_type": content_type or "",
        "uploaded_at": utc_now(),
        "uploaded_by": operator,
    }
    if original_bytes is not None:
        payload["upload_original_sha256"] = hashlib.sha256(original_bytes).hexdigest()
    if stored_sha:
        payload["image_sha256"] = stored_sha
    return payload


def artifact_code(
    scope: str,
    meta: dict[str, Any] | None = None,
    path: str | Path | None = None,
) -> str:
    """Код единицы из артефакта. Раньше кадры и классические герои выпадали."""
    meta = meta or {}
    if scope == "items":
        value = meta.get("item_id") or meta.get("code")
        if value:
            return str(value)
        index = meta.get("item_index")
        if index is not None:
            try:
                return f"predmet{int(index)}"
            except (TypeError, ValueError):
                return str(index)
        if path:
            match = re.search(r"predmet(\d+)", Path(path).name, re.IGNORECASE)
            if match:
                return f"predmet{int(match.group(1))}"
        return ""
    if scope == "locations":
        return str(meta.get("location_code") or meta.get("code") or "").strip()
    if scope == "heroes":
        value = meta.get("excel_id") or meta.get("hero_code") or meta.get("code")
        if value:
            return str(value).strip()
        index = meta.get("hero_index")
        if index is not None:
            try:
                return f"c{int(index):02d}"
            except (TypeError, ValueError):
                return str(index)
        if path:
            stem = Path(path).stem
            if re.fullmatch(r"c\d+", stem):
                return stem
            match = re.match(r"hero_(\d+)_", stem)
            if match:
                return f"c{int(match.group(1)):02d}"
        return ""
    if scope == "backgrounds":
        return str(meta.get("background") or meta.get("code") or meta.get("background_code") or "").strip()
    if scope == "frames":
        number = meta.get("frame_number", meta.get("frame"))
        shot = str(meta.get("shot_id") or "").strip()
        if number is not None:
            try:
                number = str(int(number))
            except (TypeError, ValueError):
                number = str(number)
            return f"{number}-{shot}" if shot else number
        return str(meta.get("frame_code") or meta.get("code") or "").strip()
    return ""


def artifact_unit_key(scope: str, meta: dict[str, Any] | None, path: str | Path | None = None) -> str:
    code = artifact_code(scope, meta, path)
    return f"{PREFIX[scope]}:{code}" if scope in PREFIX and code else ""


def _merge_sidecar(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Один и тот же sha может прийти из генерации, загрузки и wipe.

    Сохраняем самую «сильную» причину появления (загрузка важнее генерации),
    чтобы паспорт загрузки не затирался последующим снимком перед региеном.
    """
    merged = copy.deepcopy(old or {})
    old_rank = _SOURCE_RANK.get(str((old or {}).get("source") or ""), 0)
    new_rank = _SOURCE_RANK.get(str(new.get("source") or ""), 0)
    for key, value in new.items():
        if key in {"source", "created_at", "artifact_meta"}:
            continue
        if value not in (None, "", [], {}):
            merged[key] = copy.deepcopy(value)
    if new.get("artifact_meta") and new_rank >= old_rank:
        merged["artifact_meta"] = copy.deepcopy(new["artifact_meta"])
    elif old.get("artifact_meta") and not merged.get("artifact_meta"):
        merged["artifact_meta"] = copy.deepcopy(old["artifact_meta"])
    merged["source"] = (
        new.get("source") if new_rank > old_rank else (old.get("source") or new.get("source"))
    ) or "unknown"
    merged["created_at"] = old.get("created_at") or new.get("created_at")
    for key in (*UPLOAD_KEYS, "image_sha256"):
        if old.get(key) not in (None, "", [], {}) and new.get(key) in (None, "", [], {}):
            merged[key] = copy.deepcopy(old[key])
    return merged


def _atomic_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def archive_file(
    project: Any,
    scope: str,
    unit_key: str,
    path: str | Path | None,
    *,
    source: str | None = None,
    artifact_meta: dict[str, Any] | None = None,
    artifact_id: int | None = None,
    created_at: Any = None,
    extra: dict[str, Any] | None = None,
    archived_reason: str = "before_overwrite",
) -> dict[str, Any] | None:
    """Сохранить неизменяемую копию файла до его удаления/перезаписи."""
    if not path:
        return None
    original = Path(path)
    if not original.is_file():
        return None
    content = original.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    folder = _scope_root(project, scope) / _safe_unit(unit_key)
    folder.mkdir(parents=True, exist_ok=True)
    suffix = original.suffix.lower() or ".png"
    target = folder / f"{digest}{suffix}"
    if not target.is_file() or target.stat().st_size != len(content):
        tmp = folder / f".{digest}.{uuid.uuid4().hex}.tmp"
        try:
            tmp.write_bytes(content)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    created = (
        _iso(created_at)
        or _iso((extra or {}).get("uploaded_at"))
        or _iso((artifact_meta or {}).get("uploaded_at"))
        or datetime.fromtimestamp(original.stat().st_mtime, tz=UTC).isoformat(timespec="seconds")
    )
    resolved_source = source or source_from_artifact_meta(artifact_meta)
    info: dict[str, Any] = {
        "scope": scope,
        "unit_key": unit_key,
        "file": target.name,
        "sha256": digest,
        "image_sha256": digest,
        "size": len(content),
        "created_at": created,
        "archived_at": utc_now(),
        "source": resolved_source,
        "archived_reason": archived_reason,
        "original_path": str(original.resolve()),
        "artifact_id": artifact_id,
        "artifact_meta": copy.deepcopy(artifact_meta or {}),
    }
    info.update(upload_fields_from_meta(artifact_meta))
    if extra:
        info.update({key: copy.deepcopy(value) for key, value in extra.items() if value is not None})
    sidecar = target.with_suffix(".json")
    with _SIDECAR_LOCK:
        old: dict[str, Any] = {}
        if sidecar.is_file():
            try:
                loaded = json.loads(sidecar.read_text(encoding="utf-8"))
                old = loaded if isinstance(loaded, dict) else {}
            except (OSError, ValueError):
                old = {}
        _atomic_json(sidecar, _merge_sidecar(old, info))
    return {
        "path": str(target.resolve()),
        "sha256": digest,
        "sidecar": str(sidecar),
        **{key: value for key, value in info.items() if key not in {"artifact_meta"}},
    }


def archive_artifact(
    project: Any,
    scope: str,
    unit_key: str,
    artifact: Any,
    *,
    archived_reason: str = "before_wipe",
) -> dict[str, Any] | None:
    """Снимок конкретного артефакта вместе с его метаданными/идентификацией загрузки."""
    meta = dict(getattr(artifact, "meta", None) or {})
    return archive_file(
        project,
        scope,
        unit_key,
        getattr(artifact, "path", None),
        source=source_from_artifact_meta(meta),
        artifact_meta=meta,
        artifact_id=getattr(artifact, "id", None),
        created_at=getattr(artifact, "created_at", None),
        archived_reason=archived_reason,
    )


def archive_artifacts(
    project: Any,
    scope: str,
    unit_key: str,
    artifacts: Iterable[Any],
    *,
    archived_reason: str = "before_wipe",
) -> list[dict[str, Any]]:
    saved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for artifact in artifacts:
        path = getattr(artifact, "path", None)
        resolved = str(Path(path).resolve()) if path else ""
        if resolved and resolved in seen:
            continue
        if resolved:
            seen.add(resolved)
        result = archive_artifact(project, scope, unit_key, artifact, archived_reason=archived_reason)
        if result:
            saved.append(result)
    return saved


async def archive_current(
    session: Any,
    project: Any,
    scope: str,
    unit_key: str,
    path: str | Path | None,
    *,
    archived_reason: str = "before_overwrite",
) -> dict[str, Any] | None:
    """Сохранить текущий файл перед перезаписью вместе с его артефактом.

    ``session`` может быть ``None`` (тогда только байты). Ищем последний
    артефакт, который указывает на этот файл, чтобы сохранить промт, источник
    и паспорт загрузки для истории.
    """
    if not path:
        return None
    original = Path(path)
    if not original.is_file():
        return None
    match = None
    if session is not None:
        from sqlalchemy import select

        from app.models import Artifact, ArtifactKind

        kind = getattr(ArtifactKind, KINDS[scope])
        rows = (
            await session.execute(
                select(Artifact)
                .where(Artifact.project_id == project.id, Artifact.kind == kind)
                .order_by(Artifact.id.desc())
            )
        ).scalars().all()
        match = next(
            (
                artifact
                for artifact in rows
                if artifact.path
                and Path(artifact.path).resolve() == original.resolve()
            ),
            None,
        )
    if match is not None:
        return archive_artifact(
            project, scope, unit_key, match, archived_reason=archived_reason
        )
    return archive_file(project, scope, unit_key, original, archived_reason=archived_reason)


def scan_archived(project: Any, scope: str, unit_key: str | None = None) -> list[dict[str, Any]]:
    """Прочитать центральный архив. Возвращает также единицы без артефактов."""
    root = _scope_root(project, scope)
    if not root.is_dir():
        return []
    folders = [root / _safe_unit(unit_key)] if unit_key else sorted(p for p in root.iterdir() if p.is_dir())
    result: list[dict[str, Any]] = []
    for folder in folders:
        if not folder.is_dir():
            continue
        for sidecar in sorted(folder.glob("*.json")):
            if sidecar.name.startswith("."):
                continue
            try:
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            if unit_key and meta.get("unit_key") != unit_key:
                continue
            target = folder / str(meta.get("file") or "")
            if not target.is_file():
                digest = str(meta.get("sha256") or sidecar.stem)
                candidates = [
                    item
                    for item in folder.glob(f"{digest}.*")
                    if item.suffix.lower() not in {".json", ".tmp"}
                ]
                if not candidates:
                    continue
                target = candidates[0]
            resolved = target.resolve()
            result.append(
                {
                    "unit_key": str(meta.get("unit_key") or unit_key or ""),
                    "sha256": str(meta.get("sha256") or sidecar.stem),
                    "path": str(resolved),
                    "created_at": meta.get("created_at"),
                    "size": target.stat().st_size,
                    "meta": meta,
                }
            )
    return result
