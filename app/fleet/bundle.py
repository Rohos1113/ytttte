"""Export/import project folders for fleet montage handoff."""

from __future__ import annotations

import io
import json
import re
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Project, ProjectStatus
from app.settings import settings

MONTAGE_READY_STATUSES = frozenset(
    {
        ProjectStatus.music_ready,
        ProjectStatus.audio_ready,
    }
)

# S-04: границы распаковки. Бандлы проектов бывают большими (видео), поэтому
# лимиты щедрые, но конечные: tar-slip/zip-bomb больше не проходят.
_MAX_BUNDLE_BYTES = 2 * 1024 * 1024 * 1024
_MAX_MEMBERS = 20_000
_MAX_MEMBER_BYTES = 1024 * 1024 * 1024
_MAX_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
_MAX_MANIFEST_BYTES = 1024 * 1024
_COPY_CHUNK = 1024 * 1024
_SLUG_MAX_LEN = 120
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def mark_montage_ready(meta: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(meta or {})
    out["montage_ready"] = True
    return out


def _add_dir_to_tar(tar: tarfile.TarFile, src: Path, arc_prefix: str) -> None:
    if not src.is_dir():
        return
    src_res = src.resolve()
    for path in sorted(src.rglob("*")):
        # Симлинки не экспортируем: иначе в бандл попадёт ссылка наружу,
        # а импорт всё равно отвергает не-обычные файлы.
        if path.is_symlink() or not path.is_file():
            continue
        try:
            if not path.resolve().is_relative_to(src_res):
                continue
        except OSError:
            continue
        rel = path.relative_to(src).as_posix()
        tar.add(path, arcname=f"{arc_prefix}/{rel}")


def _validate_slug(slug: Any) -> str:
    if not isinstance(slug, str):
        raise ValueError("bundle manifest missing slug")
    s = slug.strip()
    if not s:
        raise ValueError("bundle manifest missing slug")
    if len(s) > _SLUG_MAX_LEN:
        raise ValueError("bundle manifest slug too long")
    if s in {".", ".."} or ".." in s:
        raise ValueError("bundle manifest slug unsafe")
    if any(ch in s for ch in ("/", "\\", "\x00", ":")):
        raise ValueError("bundle manifest slug unsafe")
    return s


def _normalize_member_name(name: Any, *, is_dir: bool = False) -> str:
    """Нормализовать путь члена tar и отвергнуть всё подозрительное.

    Возвращает posix-путь без ведущего `./` и завершающего `/` (для каталогов).
    Абсолютные пути, `..`, drive-буквы, NUL и пустые сегменты запрещены.
    """
    if not isinstance(name, str):
        raise ValueError("bundle member name is not a string")
    if "\x00" in name:
        raise ValueError("bundle member name contains NUL")
    n = name.replace("\\", "/")
    while n.startswith("./"):
        n = n[2:]
    if is_dir:
        n = n.rstrip("/")
    if not n:
        raise ValueError("bundle member with empty name")
    if n.startswith("/") or _DRIVE_RE.match(n):
        raise ValueError(f"bundle member has absolute path: {name!r}")
    if ":" in n:
        raise ValueError(f"bundle member has unsafe path: {name!r}")
    segments = n.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise ValueError(f"bundle member has unsafe path: {name!r}")
    # PurePosixPath — только для единообразной сериализации; проверка выше
    # важнее, потому что она не «схлопывает» `..` молча.
    return PurePosixPath(*segments).as_posix()


def _read_manifest(tar: tarfile.TarFile, member: tarfile.TarInfo) -> dict[str, Any]:
    if member.size < 0 or member.size > _MAX_MANIFEST_BYTES:
        raise ValueError("bundle manifest too large")
    fp = tar.extractfile(member)
    if fp is None:
        raise ValueError("bundle missing manifest.json")
    raw = fp.read(_MAX_MANIFEST_BYTES + 1)
    if len(raw) > _MAX_MANIFEST_BYTES:
        raise ValueError("bundle manifest too large")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("bundle manifest is not valid JSON") from exc
    if not isinstance(manifest, dict):
        raise ValueError("bundle manifest must be a JSON object")
    return manifest


def _copy_member(tar: tarfile.TarFile, member: tarfile.TarInfo, target: Path) -> int:
    extracted = tar.extractfile(member)
    if extracted is None:
        raise ValueError(f"bundle member unreadable: {member.name!r}")
    written = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as out:
        while True:
            chunk = extracted.read(_COPY_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > member.size or written > _MAX_MEMBER_BYTES:
                raise ValueError(f"bundle member exceeds declared size: {member.name!r}")
            out.write(chunk)
    if written != member.size:
        raise ValueError(f"bundle member truncated: {member.name!r}")
    return written


async def export_project_bundle(session: AsyncSession, project_id: int) -> tuple[bytes, str]:
    project = await session.get(Project, project_id)
    if project is None:
        raise ValueError(f"project #{project_id} not found")

    data_dir = project.data_dir
    if not data_dir.is_dir():
        raise ValueError(f"project data dir missing: {data_dir}")

    manifest = {
        "slug": project.slug,
        "topic": project.topic,
        "status": project.status.value if hasattr(project.status, "value") else str(project.status),
        "meta": project.meta or {},
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        info = tarfile.TarInfo(name="manifest.json")
        info.size = len(manifest_bytes)
        tar.addfile(info, io.BytesIO(manifest_bytes))
        _add_dir_to_tar(tar, data_dir, "data")
    filename = f"{project.slug}-fleet-bundle.tar.gz"
    logger.info("[#{}] fleet bundle export {} bytes", project.id, buf.tell())
    return buf.getvalue(), filename


async def import_project_bundle(
    session: AsyncSession,
    blob: bytes,
    *,
    run_assemble: bool = False,
) -> Project:
    del run_assemble  # queue step sets assembling separately

    if not isinstance(blob, (bytes, bytearray)) or not blob:
        raise ValueError("bundle is empty")
    if len(blob) > _MAX_BUNDLE_BYTES:
        raise ValueError("bundle too large")

    try:
        tar = tarfile.open(fileobj=io.BytesIO(bytes(blob)), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ValueError("bundle is not a valid tar.gz") from exc

    with tar:
        members = tar.getmembers()
        if len(members) > _MAX_MEMBERS:
            raise ValueError("bundle has too many members")

        # Первый проход: проверить все имена/типы/размеры до любой записи.
        manifest_member: tarfile.TarInfo | None = None
        data_members: list[tuple[tarfile.TarInfo, str]] = []
        seen_names: set[str] = set()
        total_bytes = 0
        for member in members:
            is_dir = member.isdir()
            if not (member.isreg() or is_dir):
                raise ValueError(f"bundle contains non-regular file: {member.name!r}")
            norm = _normalize_member_name(member.name, is_dir=is_dir)
            key = norm.casefold()
            if key in seen_names:
                raise ValueError(f"bundle contains duplicate path: {norm!r}")
            seen_names.add(key)
            if norm == "manifest.json":
                if is_dir or manifest_member is not None:
                    raise ValueError("bundle has invalid manifest.json")
                manifest_member = member
                continue
            if is_dir and norm == "data":
                # Явная запись каталога `data/` из стороннего tar-упаковщика.
                continue
            if not norm.startswith("data/"):
                raise ValueError(f"bundle contains unexpected entry: {norm!r}")
            if is_dir:
                continue
            if member.size < 0 or member.size > _MAX_MEMBER_BYTES:
                raise ValueError(f"bundle member too large: {norm!r}")
            total_bytes += member.size
            if total_bytes > _MAX_TOTAL_BYTES:
                raise ValueError("bundle uncompressed size exceeds limit")
            data_members.append((member, norm.removeprefix("data/")))

        if manifest_member is None:
            raise ValueError("bundle missing manifest.json")
        manifest = _read_manifest(tar, manifest_member)
        slug = _validate_slug(manifest.get("slug"))
        meta_raw = manifest.get("meta") or {}
        if not isinstance(meta_raw, dict):
            raise ValueError("bundle manifest meta must be an object")
        topic = manifest.get("topic")
        if topic is not None and not isinstance(topic, str):
            raise ValueError("bundle manifest topic must be a string")

        project = (await session.execute(select(Project).where(Project.slug == slug))).scalar_one_or_none()
        if project is None:
            project = Project(
                slug=slug,
                topic=topic or slug,
                status=ProjectStatus.music_ready,
            )
            session.add(project)
            await session.flush()

        meta = dict(meta_raw)
        meta["fleet_imported"] = True
        project.meta = meta
        if topic:
            project.topic = topic
        project.status = ProjectStatus.music_ready

        dest = project.data_dir
        dest_res = dest.resolve()
        data_root = Path(settings.data_dir).resolve()
        if not dest_res.is_relative_to(data_root) or dest_res == data_root:
            raise ValueError("project data dir escapes data root")
        dest.mkdir(parents=True, exist_ok=True)

        # Второй проход: распаковка с проверкой target внутри dest и лимитов.
        written_total = 0
        for member, rel in data_members:
            target = (dest / rel).resolve()
            if not target.is_relative_to(dest_res):
                raise ValueError(f"bundle member escapes project dir: {member.name!r}")
            if target == dest_res:
                raise ValueError(f"bundle member targets project root: {member.name!r}")
            written_total += _copy_member(tar, member, target)
            if written_total > _MAX_TOTAL_BYTES:
                raise ValueError("bundle uncompressed size exceeds limit")

    await session.flush()
    logger.info("[#{}] fleet bundle import slug={}", project.id, project.slug)
    return project
