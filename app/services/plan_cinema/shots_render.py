"""Картинки по кадрам-шотам: ``shots/<S1-K1>.png``.

Кадры-шоты (``attrs["кадры"]`` у сцены, например ``S12-K3``) — единица
монтажа и видео: у каждого свой ``промт_картинки`` со стилем. Нода
«Картинки» раньше рисовала одну картинку на сцену (22 PNG на 129 кадров),
из-за чего на доске монтажа у кадров не было картинок. Здесь добиваем PNG
по каждой карточке кадра.

Путь ``shots/<id>.png`` уже ищет доска монтажа
(``montage_board._shot_still_path`` → images/, shots/, scenes/), поэтому
отдельная интеграция в UI не нужна.

Пропуск при повторе: отпечаток промта и референсов в ``meta.fingerprint``
артефакта — перерисовака только когда промт/рефы реально поменялись.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from app.models import Artifact, ArtifactKind

SHOTS_SUBDIR = "shots"
_FAILURES_KEY = "shot_render_failures"


def shots_dir(project: Any) -> Path:
    return Path(project.data_dir) / SHOTS_SUBDIR


def shot_path(project: Any, shot_id: str) -> Path:
    return shots_dir(project) / f"{shot_id}.png"


def iter_shot_cards(frames: list[Any]) -> list[tuple[int, dict[str, Any]]]:
    """(номер сцены, карточка кадра) для всех кадров с промтом картинки."""
    out: list[tuple[int, dict[str, Any]]] = []
    for frame in frames:
        attrs = dict(getattr(frame, "attrs", None) or {})
        for card in attrs.get("кадры") or []:
            if not isinstance(card, dict):
                continue
            shot_id = str(card.get("id") or "").strip()
            prompt = str(card.get("промт_картинки") or "").strip()
            if not shot_id or ("image_prompt_v2" not in card and not prompt):
                continue
            if card.get("активен") is False:
                continue
            out.append((int(getattr(frame, "number", 0) or 0), card))
    return out


def _ref_files(project: Any, card: dict[str, Any]) -> list[Path]:
    """Референсы кадра: персонажи из «кто» + фон из ``фон_код`` (максимум 2)."""
    if "image_prompt_v2" in card:
        from app.services.plan_cinema.image_prompt_refs_v2 import ImagePromptV2Error

        raise ImagePromptV2Error("image_prompt_v2 requires async resolve_card_refs; legacy refs forbidden")
    base = Path(project.data_dir)
    refs: list[Path] = []
    import re

    codes = re.findall(r"\b([ci]\d{2})\b", str(card.get("кто") or ""), re.IGNORECASE)
    for code in codes:
        fp = base / "characters" / f"{code.lower()}.png"
        if fp.is_file():
            refs.append(fp)
            break
    bg_code = str(card.get("фон_код") or "").strip()
    if bg_code:
        fp = base / "backgrounds" / f"{bg_code}.png"
        if fp.is_file():
            refs.append(fp)
    items = card.get("предметы") or []
    if isinstance(items, list):
        for code in items:
            fp = base / "items" / f"{str(code).strip().lower()}.png"
            if fp.is_file():
                refs.append(fp)
                break
    return refs[:2]


def _model_settings(project: Any) -> dict[str, Any]:
    from app.services.plan_cinema.backgrounds_render import _model_settings as _bg_settings

    return _bg_settings(project)


async def _record(
    session: Any,
    project: Any,
    *,
    shot_id: str,
    frame_number: int,
    path: Path,
    prompt: str,
    refs: list[Path],
    fingerprint: str | None = None,
    source_fingerprint: str | None = None,
) -> None:
    from sqlalchemy import select

    fingerprint = fingerprint or hashlib.sha1(
        f"{prompt}|{'|'.join(str(r) for r in refs)}".encode()
    ).hexdigest()[:16]
    meta = {
        "shot_id": shot_id,
        "frame_number": frame_number,
        "description": shot_id,
        "source": "plan_cinema.shots",
        "prompt_chars": len(prompt),
        "fingerprint": fingerprint,
        "mtime": int(path.stat().st_mtime),
        "refs": [str(r.name) for r in refs],
    }
    # Проверка картинок по нодам (scope frames) собирает единицы по
    # Artifact.frame_id: без него кадры-шоты выпадают из проверки.
    from app.models import Frame

    frame_id = (
        await session.execute(
            select(Frame.id).where(Frame.project_id == project.id, Frame.number == frame_number)
        )
    ).scalars().first()
    frame_id = int(frame_id) if frame_id is not None else None
    if source_fingerprint is not None:
        meta.update(image_prompt_version=2, source_fingerprint=source_fingerprint)
    rows = (
        (
            await session.execute(
                select(Artifact).where(
                    Artifact.project_id == project.id,
                    Artifact.kind == ArtifactKind.scene_image,
                )
            )
        )
        .scalars()
        .all()
    )
    for art in rows:
        if (art.meta or {}).get("shot_id") == shot_id:
            art.path = str(path)
            art.meta = {**(art.meta or {}), **meta}
            if frame_id is not None:
                art.frame_id = frame_id
            return
    import uuid

    session.add(
        Artifact(
            project_id=project.id,
            kind=ArtifactKind.scene_image,
            frame_id=frame_id,
            uuid=uuid.uuid4().hex,
            path=str(path),
            storage_key="",
            meta=meta,
        )
    )


async def _has_current_artifact(session: Any, project: Any, shot_id: str, path: Path, fingerprint: str) -> bool:
    from sqlalchemy import select

    rows = (await session.execute(
        select(Artifact).where(Artifact.project_id == project.id, Artifact.kind == ArtifactKind.scene_image)
        .execution_options(populate_existing=True)
    )).scalars().all()
    matching = [art for art in rows if (art.meta or {}).get("shot_id") == shot_id]
    return bool(len(matching) == 1 and (matching[0].meta or {}).get("fingerprint") == fingerprint
                and Path(matching[0].path or "").resolve() == path.resolve())


async def render_one(
    session: Any,
    project: Any,
    *,
    shot_id: str,
    frame_number: int,
    prompt: str,
    refs: list[Path],
    force: bool = False,
    record: bool = True,
    gpt: Any | None = None,
    gpt_rewrite: bool = False,
    preserve_prompt: bool = False,
    fingerprint: str | None = None,
    source_fingerprint: str | None = None,
) -> Path | None:
    path = shot_path(project, shot_id)
    current = path.is_file() and path.stat().st_size > 32 and not force
    if current and fingerprint is not None:
        current = await _has_current_artifact(session, project, shot_id, path, fingerprint)
    if current:
        if record:
            await _record(
                session,
                project,
                shot_id=shot_id,
                frame_number=frame_number,
                path=path,
                prompt=prompt,
                refs=refs,
                fingerprint=fingerprint,
                source_fingerprint=source_fingerprint,
            )
        return path
    text = (prompt or "") if preserve_prompt else (prompt or "").strip()
    if not text:
        return None
    cfg = _model_settings(project)
    if preserve_prompt:
        from app.services.plan_cinema.image_prompt_refs_v2 import validate_reference_transport

        validate_reference_transport(project, refs, model_slug=cfg.get("model_slug"))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    if tmp.exists():
        tmp.unlink()
    from app.services.outsee_retry import generate_image_with_retries

    logger.info(
        "[#{}] кадр {}: рисую ({}, стиль карточки)",
        getattr(project, "id", "?"),
        shot_id,
        cfg["aspect_slug"],
    )
    try:
        await generate_image_with_retries(
            None,
            gpt if gpt_rewrite else None,
            prompt=text,
            out_path=tmp,
            max_attempts_per_prompt=1 if preserve_prompt else 2,
            gpt_rewrite=bool(gpt_rewrite and gpt is not None and not preserve_prompt),
            **({"preserve_prompt": True} if preserve_prompt else {}),
            aspect_ratio=cfg["aspect_slug"],
            model_slug=cfg["model_slug"],
            resolution=cfg["resolution_slug"],
            quality=cfg["quality_slug"],
            reference_image=refs or None,
            project_id=getattr(project, "id", None),
        )
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    if not tmp.is_file() or tmp.stat().st_size <= 32:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise RuntimeError("провайдер не вернул файл картинки")
    os.replace(tmp, path)
    if record:
        await _record(
            session,
            project,
            shot_id=shot_id,
            frame_number=frame_number,
            path=path,
            prompt=prompt,
            refs=refs,
            fingerprint=fingerprint,
            source_fingerprint=source_fingerprint,
        )
    return path


async def _commit_progress(session: Any) -> None:
    """Сразу записать в базу готовый кадр, а не ждать конца сотни картинок.

    Шаг «Картинки» держит одну сессию на весь прогон: без промежуточного
    коммита артефакт лежит в памяти, пока рисуется последний шот, и нода
    «Картинки»/доска показывают пусто при готовых PNG на диске.
    «database is locked» — не повод потерять уже нарисованное: ждём и повторяем.
    """
    from sqlalchemy.exc import OperationalError

    for attempt in range(1, 6):
        try:
            await session.commit()
            return
        except OperationalError as exc:  # noqa: PERF203 — короткий цикл повторов
            if "locked" not in str(exc).lower() or attempt == 5:
                logger.warning("shots_render: commit кадра не прошёл — {}", exc)
                return
            try:
                await session.rollback()
            except Exception:  # noqa: BLE001 — сессия уже могла отвалиться
                return
            await asyncio.sleep(0.3 * attempt)


async def render_missing(
    session: Any,
    project: Any,
    frames: list[Any],
    *,
    force: bool = False,
    concurrency: int | None = None,
) -> tuple[int, int]:
    """Дорисовать PNG по кадрам-шотам. Возврат: (нарисовано, уже было)."""
    cards = iter_shot_cards(frames)
    if not cards:
        return 0, 0
    limit = concurrency or int(os.getenv("SHOTS_CONCURRENCY", "3") or "3")
    sem = asyncio.Semaphore(max(1, limit))
    lock = asyncio.Lock()
    drawn = 0
    skipped = 0
    failures: dict[str, str] = {}

    async def one(frame_number: int, card: dict[str, Any]) -> None:
        nonlocal drawn, skipped
        shot_id = str(card.get("id") or "").strip()
        is_v2 = "image_prompt_v2" in card
        path = shot_path(project, shot_id)
        async with sem:
            try:
                fingerprint = None
                source_fingerprint = None
                if is_v2:
                    from app.services.plan_cinema.image_prompt_refs_v2 import resolve_card_refs

                    # Shared AsyncSession reads and writes must not overlap.
                    # Resolve inside the concurrency slot, not before a long wait.
                    async with lock:
                        resolved = await resolve_card_refs(session, project, card)
                        prompt, refs = resolved.prompt, resolved.refs
                        fingerprint = resolved.fingerprint
                        source_fingerprint = resolved.source_fingerprint
                        current = (path.is_file() and path.stat().st_size > 32 and not force
                                   and await _has_current_artifact(session, project, shot_id, path, fingerprint))
                else:
                    prompt = str(card.get("промт_картинки") or "").strip()
                    refs = _ref_files(project, card)
                    current = path.is_file() and path.stat().st_size > 32 and not force
                if current:
                    async with lock:
                        await _record(
                            session, project, shot_id=shot_id, frame_number=frame_number,
                            path=path, prompt=prompt, refs=refs,
                            fingerprint=fingerprint, source_fingerprint=source_fingerprint,
                        )
                        await _commit_progress(session)
                        skipped += 1
                    return
                await render_one(
                    session,
                    project,
                    shot_id=shot_id,
                    frame_number=frame_number,
                    prompt=prompt,
                    refs=refs,
                    force=force or is_v2,
                    record=False,
                    preserve_prompt=is_v2,
                )
                async with lock:
                    await _record(
                        session,
                        project,
                        shot_id=shot_id,
                        frame_number=frame_number,
                        path=path,
                        prompt=prompt,
                        refs=refs,
                        fingerprint=fingerprint,
                        source_fingerprint=source_fingerprint,
                    )
                    await _commit_progress(session)
                    drawn += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[#{}] кадр {}: не нарисован — {}",
                    getattr(project, "id", "?"),
                    shot_id,
                    exc,
                )
                failures[shot_id] = str(exc)[:300]

    await asyncio.gather(*(one(fn, card) for fn, card in cards))

    meta = dict(project.meta or {})
    if failures:
        meta[_FAILURES_KEY] = {
            "codes": sorted(failures),
            "errors": failures,
            "at": datetime.utcnow().isoformat(timespec="seconds"),
        }
    else:
        meta.pop(_FAILURES_KEY, None)
    project.meta = meta
    await session.flush()
    logger.info(
        "[#{}] generate_images: кадры-шоты — нарисовано {}, готовых {}, провалов {}",
        getattr(project, "id", "?"),
        drawn,
        skipped,
        len(failures),
    )
    return drawn, skipped
