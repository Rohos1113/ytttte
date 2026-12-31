"""Доступ к локальным медиафайлам только из разрешённых data-каталогов.

Раньше `GET /api/outsee-create/download` и KIE-загрузчик принимали любой путь
ОС (`.env`, `state.db`, чужие проекты). Здесь один whitelist корней и одна
проверка владельца через `file_scope.assert_readable`.

Разрешены только каталоги, где реально лежат медиа:
`data/generations`, `data/tenants`, `data/videos`, `data/batches`.
Всё остальное (`data/library`, `data/prompts`, корень репозитория, `.env`)
отклоняется ещё до проверки арендатора. Симлинк, ведущий наружу, отсекается
через `resolve()` + `is_relative_to`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from app.settings import settings

ALLOWED_DATA_SUBDIRS: tuple[str, ...] = ("generations", "tenants", "videos", "batches")


class LocalFileAccessError(ValueError):
    """Путь вне разрешённых корней либо недопустимая форма ссылки."""

    status_code = 400


class LocalFileNotFound(LocalFileAccessError):
    """Путь внутри разрешённых корней, но файла нет (или он чужой)."""

    status_code = 404


def allowed_roots(data_dir: Path | str | None = None) -> list[Path]:
    base = Path(data_dir or settings.data_dir).resolve()
    return [(base / name).resolve() for name in ALLOWED_DATA_SUBDIRS]


def _is_inside_allowed(path: Path, roots: list[Path]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def _reject_traversal(raw: str) -> None:
    norm = raw.replace("\\", "/")
    parts = norm.split("/")
    if ".." in parts:
        raise LocalFileAccessError("path traversal запрещён")
    if "\x00" in raw or "\x00" in norm:
        raise LocalFileAccessError("NUL в пути запрещён")


def _reject_unc_and_ads(raw: str) -> None:
    """Сетевые UNC-пути и alternate data streams не бывают легитимным медиа."""
    if raw.startswith(("\\\\", "//")):
        raise LocalFileAccessError("сетевой путь запрещён")
    if ":" in raw:
        # Единственное допустимое двоеточие — буква диска в абсолютном пути
        # (`C:\...` / `C:/...`); остальное — ADS (`file:stream`), UNC или
        # drive-relative (`C:foo`), которые легко обходят whitelist.
        drive_abs = len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in "/\\"
        if not drive_abs:
            raise LocalFileAccessError("недопустимый путь (двоеточие)")


def resolve_existing_local_file(
    raw: str,
    *,
    data_dir: Path | str | None = None,
) -> Path:
    """Найти существующий файл под разрешённым корнем.

    Принимает абсолютный путь (как его присылает фронт) и относительные формы:
    от `data_dir`, от `data_dir/generations` или просто имя файла генерации.
    Наружу за whitelist не выходит; существующий файл снаружи — 400, отсутствие
    внутри whitelist — 404.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise LocalFileAccessError("пустой путь")
    s = raw.strip()
    _reject_traversal(s)
    _reject_unc_and_ads(s)
    base = Path(data_dir or settings.data_dir).resolve()
    roots = allowed_roots(base)
    p_raw = Path(s)
    has_sep = "/" in s or "\\" in s

    candidates: list[Path] = []
    if p_raw.is_absolute():
        # Абсолютный путь проверяем только как есть: подстановки вида
        # base / "C:/..." на Windows дают неожиданные результаты.
        candidates.append(p_raw)
    else:
        # Относительные формы: как есть от CWD (легаси `data/generations/...`
        # из корня репозитория), от data_dir и от generations. Голое имя файла
        # ищем только в generations, не подставляя его к чужому подкаталогу
        # (иначе `library/x.png` мог бы найти одноимённый файл в generations).
        # CWD-вариант безопасен: итог всё равно обязан попасть в whitelist.
        candidates.append(p_raw)
        candidates.append(base / s)
        if has_sep:
            candidates.append(base / "generations" / s)
        else:
            candidates.append(base / "generations" / p_raw.name)

    saw_inside = False
    seen: set[Path] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except (OSError, ValueError):
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        inside = _is_inside_allowed(resolved, roots)
        if not inside:
            continue
        saw_inside = True
        if resolved.is_file():
            return resolved
    if saw_inside:
        raise LocalFileNotFound("файл не найден")
    raise LocalFileAccessError("файл вне разрешённых каталогов")


def resolve_generation_url_path(
    url: str,
    *,
    data_dir: Path | str | None = None,
) -> Path:
    """`/api/generations/<rel>` → локальный файл (без сетевого запроса)."""
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise LocalFileAccessError("некорректный URL") from exc
    prefix = "/api/generations/"
    if not parsed.path.startswith(prefix):
        raise LocalFileAccessError("не ссылка на генерацию")
    rel = unquote(parsed.path[len(prefix) :])
    if (
        not rel
        or "\x00" in rel
        or rel.startswith(("/", "\\"))
        or ".." in rel.replace("\\", "/").split("/")
        or ":" in rel
    ):
        raise LocalFileAccessError("некорректный путь генерации")
    base = Path(data_dir or settings.data_dir).resolve()
    roots = allowed_roots(base)
    try:
        resolved = (base / "generations" / rel).resolve()
    except (OSError, ValueError) as exc:
        raise LocalFileAccessError("некорректный путь генерации") from exc
    if not _is_inside_allowed(resolved, roots):
        raise LocalFileAccessError("путь генерации вне разрешённых каталогов")
    if not resolved.is_file():
        raise LocalFileNotFound("файл генерации не найден")
    return resolved


def resolve_files_url_path(
    url: str,
    *,
    data_dir: Path | str | None = None,
) -> Path:
    """`/api/files?path=<путь>` → локальный файл (без сетевого запроса)."""
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise LocalFileAccessError("некорректный URL") from exc
    if parsed.path.rstrip("/") != "/api/files":
        raise LocalFileAccessError("не ссылка /api/files")
    values = parse_qs(parsed.query).get("path")
    if not values or not values[0]:
        raise LocalFileAccessError("в ссылке /api/files нет path")
    return resolve_existing_local_file(values[0], data_dir=data_dir)


async def resolve_internal_media_url(
    session: Any,
    url: str,
    *,
    data_dir: Path | str | None = None,
) -> Path:
    """Внутренняя ссылка VIA (`/api/files`, `/api/generations`, `/api/artifacts`) → файл.

    Внешние URL сюда не попадают: вызывающий код сначала отличает свой API от
    публичного URL. Для артефакта путь берётся из БД (с RLS) и затем ещё раз
    проверяется whitelist'ом и `assert_readable`.
    """
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise LocalFileAccessError("некорректный URL") from exc
    path = parts.path
    if path.startswith("/api/generations/"):
        return resolve_generation_url_path(url, data_dir=data_dir)
    if path.startswith("/api/files"):
        return resolve_files_url_path(url, data_dir=data_dir)
    if path.startswith("/api/artifacts/"):
        m = re.match(r"^/api/artifacts/([A-Za-z0-9_-]{1,128})/file$", path)
        if not m:
            raise LocalFileAccessError("некорректная ссылка на артефакт")
        from sqlalchemy import select

        from app.models import Artifact

        art = (
            await session.execute(select(Artifact).where(Artifact.uuid == m.group(1)))
        ).scalar_one_or_none()
        if art is None or not art.path:
            raise LocalFileNotFound("артефакт не найден")
        return resolve_existing_local_file(art.path, data_dir=data_dir)
    raise LocalFileAccessError("неподдерживаемая внутренняя ссылка")


async def assert_local_readable(session: Any, path: Path) -> None:
    """Проверить владельца файла через file_scope; чужой → 404.

    В owner-режиме проверка выключена внутри `assert_readable`; whitelist
    корней от этого не зависит и уже применён до вызова.
    """
    from app.services.file_scope import ForeignFile, assert_readable

    try:
        await assert_readable(session, path)
    except ForeignFile as exc:
        raise LocalFileNotFound("файл не найден") from exc
