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
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from app.models import Artifact, ArtifactKind

SHOTS_SUBDIR = "shots"
_FAILURES_KEY = "shot_render_failures"
END_SHOT_SUFFIX = "-END"


def shots_dir(project: Any) -> Path:
    return Path(project.data_dir) / SHOTS_SUBDIR


def shot_path(project: Any, shot_id: str) -> Path:
    return shots_dir(project) / f"{shot_id}.png"


def end_shot_id(shot_id: str) -> str:
    return f"{shot_id}{END_SHOT_SUFFIX}"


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
            if not shot_id or ("image_prompt" not in card and not prompt):
                continue
            if card.get("активен") is False:
                continue
            out.append((int(getattr(frame, "number", 0) or 0), card))
    return out


def _ref_files(project: Any, card: dict[str, Any]) -> list[Path]:
    """Референсы кадра: персонажи из «кто» + фон из ``фон_код`` (максимум 2)."""
    if "image_prompt" in card:
        from app.services.plan_cinema.image_prompt_refs_v2 import ImagePromptV2Error

        raise ImagePromptV2Error("image_prompt requires async resolve_card_refs; legacy refs forbidden")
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
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "fingerprint": fingerprint,
        "mtime": int(path.stat().st_mtime),
        "refs": [str(r.name) for r in refs],
    }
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
            return
    import uuid

    session.add(
        Artifact(
            project_id=project.id,
            kind=ArtifactKind.scene_image,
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
    tmp = path.with_name(f"{path.name}.{os.urandom(4).hex()}.part")
    if tmp.exists():
        tmp.unlink()
    from app.services.img_streams import acquire_image_slot
    from app.services.outsee_retry import generate_image_with_retries

    logger.info(
        "[#{}] кадр {}: рисую ({}, стиль карточки)",
        getattr(project, "id", "?"),
        shot_id,
        cfg["aspect_slug"],
    )
    try:
        async with acquire_image_slot():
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
    from app.services.image_history import archive_current, unit_lock

    unit_key = f"frame:{frame_number}-{shot_id}"
    try:
        async with unit_lock(project.id, "frames", unit_key):
            await archive_current(
                session,
                project,
                "frames",
                unit_key,
                path,
                archived_reason="before_overwrite",
            )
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
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


_SHOT_ID_RE = re.compile(r"^s(\d+)-k(\d+)$", re.IGNORECASE)


class ShotTargetError(LookupError):
    """Кадр или карточка шота не найдены."""


class ShotReferenceError(RuntimeError):
    """Референсы шота не разрешились."""


def normalize_shot_phase(shot_id: str) -> tuple[str, bool]:
    """``S1-K1``/``S1-K1-END`` → канонический id карточки и фазу end."""
    text = str(shot_id or "").strip()
    is_end = text.upper().endswith(END_SHOT_SUFFIX)
    base = text[: -len(END_SHOT_SUFFIX)] if is_end else text
    matched = _SHOT_ID_RE.match(base)
    if not matched:
        raise ValueError(f"неверный id шота: {shot_id!r}")
    return f"S{int(matched.group(1))}-K{int(matched.group(2))}", is_end


async def regenerate_shot_image(
    session: Any,
    project: Any,
    *,
    frame_number: int,
    shot_id: str,
    reference_snapshot: Any = None,
) -> tuple[str, Path]:
    """Перерисовать картинку шота по его промту — общий путь ручки и очереди."""
    from sqlalchemy import select

    from app.models import Frame

    card_id, is_end = normalize_shot_phase(shot_id)
    target_id = end_shot_id(card_id) if is_end else card_id
    frame = (
        await session.execute(
            select(Frame).where(
                Frame.project_id == project.id,
                Frame.number == int(frame_number),
            )
        )
    ).scalar_one_or_none()
    if frame is None:
        raise ShotTargetError(f"кадр {frame_number} не найден")
    attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
    cards = [dict(c) for c in (attrs.get("кадры") or []) if isinstance(c, dict)]
    card = next((c for c in cards if str(c.get("id") or "") == card_id), None)
    if card is None:
        raise ShotTargetError(f"шот {card_id} не найден в кадре")
    prompt = str(
        card.get("промт_картинки_конец" if is_end else "промт_картинки") or ""
    ).strip()
    render_options: dict[str, Any] = {}
    if "image_prompt" in card:
        from app.services.plan_cinema.image_prompt_refs_v2 import resolve_card_refs

        try:
            resolved = await resolve_card_refs(
                session, project, card, phase="end" if is_end else "start"
            )
        except ValueError as exc:
            raise ShotReferenceError(str(exc)) from exc
        prompt = resolved.prompt
        refs = resolved.refs
        render_options = {
            "preserve_prompt": True,
            "fingerprint": resolved.fingerprint,
            "source_fingerprint": resolved.source_fingerprint,
        }
    else:
        if not prompt:
            raise ValueError("у шота нет промта картинки")
        refs = _ref_files(project, card)
    if reference_snapshot is not None:
        from app.services.montage_prompt_change_refs import resolve_shot_change_inputs

        _current_prompt, effective_refs = await resolve_shot_change_inputs(
            session, project, card, is_end=is_end,
        )
        reference_snapshot.assert_current(effective_refs)
        refs = reference_snapshot.files
    path = await render_one(
        session,
        project,
        shot_id=target_id,
        frame_number=frame_number,
        prompt=prompt,
        refs=refs,
        force=True,
        **render_options,
    )
    if path is None:
        raise RuntimeError("провайдер не вернул картинку")
    return target_id, path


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
    from app.services.img_streams import clamp_img_streams, get_img_streams

    limit = get_img_streams(project) if concurrency is None else clamp_img_streams(concurrency)
    sem = asyncio.Semaphore(max(1, limit))
    lock = asyncio.Lock()
    drawn = 0
    skipped = 0
    failures: dict[str, str] = {}

    async def one(frame_number: int, card: dict[str, Any]) -> None:
        nonlocal drawn, skipped
        shot_id = str(card.get("id") or "").strip()
        is_v2 = "image_prompt" in card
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
                if limit == 0:
                    raise RuntimeError("Генерация картинок отключена: outsee_streams=0")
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

    await asyncio.gather(*(one(frame_number, card) for frame_number, card in cards))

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


async def render_end_missing(
    session: Any,
    project: Any,
    frames: list[Any],
    *,
    force: bool = False,
    concurrency: int | None = None,
) -> tuple[int, int]:
    """Дорисовать END-кадры пар ``старт/конец`` в ``shots/<S1-K1>-END.png``."""
    cards = [
        (frame_number, card)
        for frame_number, card in iter_shot_cards(frames)
        if (card.get("image_prompt") or {}).get("status") == "ready"
        and isinstance((card.get("image_prompt") or {}).get("end"), dict)
    ]
    if not cards:
        return 0, 0
    from app.services.img_streams import clamp_img_streams, get_img_streams

    limit = get_img_streams(project) if concurrency is None else clamp_img_streams(concurrency)
    sem = asyncio.Semaphore(max(1, limit))
    lock = asyncio.Lock()
    drawn = 0
    skipped = 0
    failures: dict[str, str] = {}

    async def one(frame_number: int, card: dict[str, Any]) -> None:
        nonlocal drawn, skipped
        shot_id = str(card.get("id") or "").strip()
        end_id = end_shot_id(shot_id)
        path = shot_path(project, end_id)
        async with sem:
            try:
                from app.services.plan_cinema.image_prompt_refs_v2 import resolve_card_refs

                async with lock:
                    resolved = await resolve_card_refs(session, project, card, phase="end")
                    prompt, refs = resolved.prompt, resolved.refs
                    fingerprint = resolved.fingerprint
                    source_fingerprint = resolved.source_fingerprint
                    current = (
                        path.is_file()
                        and path.stat().st_size > 32
                        and not force
                        and await _has_current_artifact(session, project, end_id, path, fingerprint)
                    )
                if current:
                    async with lock:
                        await _record(
                            session, project, shot_id=end_id, frame_number=frame_number,
                            path=path, prompt=prompt, refs=refs,
                            fingerprint=fingerprint, source_fingerprint=source_fingerprint,
                        )
                        await _commit_progress(session)
                        skipped += 1
                    return
                if limit == 0:
                    raise RuntimeError("Генерация картинок отключена: outsee_streams=0")
                await render_one(
                    session,
                    project,
                    shot_id=end_id,
                    frame_number=frame_number,
                    prompt=prompt,
                    refs=refs,
                    force=True,
                    record=False,
                    preserve_prompt=True,
                )
                async with lock:
                    await _record(
                        session, project, shot_id=end_id, frame_number=frame_number,
                        path=path, prompt=prompt, refs=refs,
                        fingerprint=fingerprint, source_fingerprint=source_fingerprint,
                    )
                    await _commit_progress(session)
                    drawn += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[#{}] кадр {} (конец): не нарисован — {}",
                    getattr(project, "id", "?"),
                    end_id,
                    exc,
                )
                failures[end_id] = str(exc)[:300]

    await asyncio.gather(*(one(frame_number, card) for frame_number, card in cards))

    meta = dict(project.meta or {})
    existing = meta.get(_FAILURES_KEY) or {}
    merged = {
        code: message
        for code, message in dict(existing.get("errors") or {}).items()
        if not code.endswith(END_SHOT_SUFFIX)
    }
    merged.update(failures)
    if merged:
        meta[_FAILURES_KEY] = {
            "codes": sorted(merged),
            "errors": merged,
            "at": datetime.utcnow().isoformat(timespec="seconds"),
        }
    else:
        meta.pop(_FAILURES_KEY, None)
    project.meta = meta
    await session.flush()
    logger.info(
        "[#{}] generate_images: END-кадры — нарисовано {}, готовых {}, провалов {}",
        getattr(project, "id", "?"),
        drawn,
        skipped,
        len(failures),
    )
    return drawn, skipped


_V2_PHASE_ATTEMPTS = 3


def _v2_phase_units(cards: list[tuple[int, dict[str, Any]]], frames: list[Any]) -> tuple[list[dict[str, Any]], dict[tuple[str, str], set[tuple[str, str]]]]:
    """Phases to draw and their hard dependencies (reference chain + own START)."""
    from app.services.plan_cinema.reference_chain import build_scene_chain

    units: list[dict[str, Any]] = []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for frame_number, card in cards:
        shot_id = str(card.get("id") or "").strip()
        if not shot_id:
            continue
        contract = card.get("image_prompt") or {}
        phases = ["start"]
        if contract.get("status") == "ready" and isinstance(contract.get("end"), dict):
            phases.append("end")
        for phase in phases:
            unit_id = end_shot_id(shot_id) if phase == "end" else shot_id
            unit: dict[str, Any] = {
                "frame_number": frame_number,
                "card": card,
                "shot_id": shot_id,
                "phase": phase,
                "unit_id": unit_id,
            }
            units.append(unit)
            by_key[(shot_id, phase)] = unit
    deps: dict[tuple[str, str], set[tuple[str, str]]] = {key: set() for key in by_key}
    by_frame: dict[int, list[dict[str, Any]]] = {}
    for unit in units:
        by_frame.setdefault(unit["frame_number"], []).append(unit)
    for frame in frames:
        frame_no = getattr(frame, "number", None)
        frame_units = by_frame.get(frame_no, []) if isinstance(frame_no, int) else []
        if not frame_units:
            continue
        scene_cards: list[Mapping[str, Any]] = [
            card for card in (getattr(frame, "attrs", None) or {}).get("кадры", [])
            if isinstance(card, dict) and card.get("активен") is not False
        ]
        if not scene_cards:
            continue
        chain = build_scene_chain(scene_cards)
        for unit in frame_units:
            key = (unit["shot_id"], unit["phase"])
            entry = chain.get(key) or {}
            previous = entry.get("previous")
            if isinstance(previous, dict):
                dep = (str(previous.get("shot_id") or ""), str(previous.get("phase") or ""))
                if dep != key and dep in by_key:
                    deps[key].add(dep)
            if unit["phase"] == "end":
                own_start = (unit["shot_id"], "start")
                if own_start in by_key:
                    deps[key].add(own_start)
    return units, deps


async def render_v2_ordered(
    session: Any,
    project: Any,
    frames: list[Any],
    *,
    force: bool = False,
) -> tuple[int, int]:
    """V2-кадры параллельно до ``img_streams`` с ожиданием референсов.

    Независимые кадры уходят провайдеру одновременно (до лимита проекта),
    но кадр ждёт предыдущий кадр своей цепочки референсов и START своего шота.
    Операции с БД (resolve/record/commit) сериализованы одним lock, поэтому
    общая AsyncSession не используется конкурентно. Возврат: (нарисовано, уже было).
    """
    cards = list(iter_shot_cards(frames))
    if not cards:
        return 0, 0
    from app.services.img_streams import get_img_streams
    from app.services.plan_cinema.image_prompt_refs_v2 import resolve_card_refs

    limit = get_img_streams(project)
    units, deps = _v2_phase_units(cards, frames)
    if not units:
        return 0, 0
    sem = asyncio.Semaphore(max(1, limit))
    db_lock = asyncio.Lock()
    events = {key: asyncio.Event() for key in deps}
    drawn = 0
    skipped = 0
    failures: dict[str, str] = {}

    async def run_unit(unit: dict[str, Any]) -> None:
        nonlocal drawn, skipped
        key = (unit["shot_id"], unit["phase"])
        unit_id = unit["unit_id"]
        path = shot_path(project, unit_id)
        for dep in deps.get(key, ()):
            event = events.get(dep)
            if event is not None:
                await event.wait()
        label = f"{unit_id} (конец)" if unit["phase"] == "end" else unit_id
        last_exc: Exception | None = None
        for attempt in range(1, _V2_PHASE_ATTEMPTS + 1):
            try:
                async with db_lock:
                    resolved = await resolve_card_refs(session, project, unit["card"], phase=unit["phase"])
                    prompt, refs = resolved.prompt, resolved.refs
                    fingerprint = resolved.fingerprint
                    source_fingerprint = resolved.source_fingerprint
                    current = (
                        path.is_file()
                        and path.stat().st_size > 32
                        and not force
                        and await _has_current_artifact(session, project, unit_id, path, fingerprint)
                    )
                    if current:
                        await _record(
                            session, project, shot_id=unit_id, frame_number=unit["frame_number"],
                            path=path, prompt=prompt, refs=refs,
                            fingerprint=fingerprint, source_fingerprint=source_fingerprint,
                        )
                        await _commit_progress(session)
                        skipped += 1
                        events[key].set()
                        return
                if limit == 0:
                    raise RuntimeError("Генерация картинок отключена: outsee_streams=0")
                async with sem:
                    await render_one(
                        session,
                        project,
                        shot_id=unit_id,
                        frame_number=unit["frame_number"],
                        prompt=prompt,
                        refs=refs,
                        force=True,
                        record=False,
                        preserve_prompt=True,
                    )
                async with db_lock:
                    await _record(
                        session, project, shot_id=unit_id, frame_number=unit["frame_number"],
                        path=path, prompt=prompt, refs=refs,
                        fingerprint=fingerprint, source_fingerprint=source_fingerprint,
                    )
                    await _commit_progress(session)
                    drawn += 1
                events[key].set()
                return
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt >= _V2_PHASE_ATTEMPTS:
                    break
                logger.warning(
                    "[#{}] кадр {}: попытка {}/{} не удалась — {}; повторяю",
                    getattr(project, "id", "?"),
                    label,
                    attempt,
                    _V2_PHASE_ATTEMPTS,
                    exc,
                )
                await asyncio.sleep(min(2.0, 0.5 * attempt))
        logger.warning(
            "[#{}] кадр {}: не нарисован после {} попыток — {}",
            getattr(project, "id", "?"),
            label,
            _V2_PHASE_ATTEMPTS,
            last_exc,
        )
        failures[unit_id] = str(last_exc)[:300]
        events[key].set()

    await asyncio.gather(*(run_unit(unit) for unit in units))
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
        "[#{}] generate_images: кадры-шоты (параллельно до {}, с ожиданием референсов) — нарисовано {}, готовых {}, провалов {}",
        getattr(project, "id", "?"),
        limit,
        drawn,
        skipped,
        len(failures),
    )
    return drawn, skipped
