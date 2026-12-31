"""Применить правки панели монтажа: trim + очередь regen.

Потоки как у генерации: meta.outsee_streams + общий acquire_image_slot
(лимит слотов Outsee тот же, что у Create/img/video).

Порядок обязательный:
  1) сначала ВСЕ картинки, потом ВСЕ видео;
  2) «первый кадр» (shot1) → «второй кадр» (shot2) внутри одного frame #;
  3) разные frame # — до N параллельно (как нода img).
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections import defaultdict
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.models import Frame, Project
from app.services.db_busy import is_db_busy
from app.services.img_streams import acquire_image_slot, get_img_streams
from app.services.montage_ai_change import (
    character_ids_from_prompt,
    load_img_pr_master,
    rewrite_prompt_via_gpt,
    write_ai_change_db_card,
)
from app.services.montage_board_meta import (
    add_failed_highlight,
    add_highlight,
    clear_failed_highlight,
    montage_meta,
    public_board_meta,
    set_montage_meta,
    slot_key_from_op,
    touch_applied,
)
from app.services.montage_board_regen import (
    _frame_by_number,
    execute_image_regen,
    execute_video_regen,
    finalize_image_regen,
    finalize_video_regen,
    prepare_image_regen,
    prepare_video_regen,
    resolve_image_prompt,
)
from app.services.montage_coverage_ops import COVERAGE_OP_TYPES, apply_coverage_op

ProgressCb = Callable[[int, int, dict[str, Any]], Awaitable[None]]


# Совпадает с порогами outsee-валидации — не финализируем stub/placeholder.
_READY_IMAGE_BYTES = 200_000
_READY_VIDEO_BYTES = 80_000

_IMAGE_OP_TYPES = frozenset(
    {
        "image_regen",
        "image_regen_prompt",
        "image_regen_correction",
        "image_ai_change",
        "image_free_describe",
        "image_regen_shot",
        "image_ai_change_shot",
    }
)
_VIDEO_OP_TYPES = frozenset({"video_regen", "video_regen_prompt", "video_ai_change"})


def _ready_local_asset(path: Path, *, min_bytes: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size >= min_bytes
    except OSError:
        return False


def _is_sqlite_locked(exc: BaseException) -> bool:
    """Конкурент держит базу. Имя историческое: на Postgres это код
    SQLSTATE, а не текст, — распознаёт `db_busy.is_db_busy`."""
    return is_db_busy(exc)


def _is_sqlite_transient(exc: BaseException) -> bool:
    """Locked / poisoned session после параллельного flush — можно retry."""
    msg = str(exc).lower()
    return _is_sqlite_locked(exc) or (
        "rolled back due to a previous exception" in msg
        or "invalid transaction is rolled back" in msg
        or "this session's transaction has been rolled back" in msg
    )


async def _call_with_sqlite_retry(
    factory,
    *,
    project_id: int,
    frame_number: int,
    label: str,
    attempts: int = 7,
):
    """Повторить короткую DB-операцию при SQLite lock / rollback."""
    last: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            return await factory()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if _is_sqlite_transient(exc) and attempt < attempts:
                wait = min(2.0 * attempt, 10.0)
                logger.warning(
                    "montage {} #{} F{} sqlite transient ({}/{}), wait {:.1f}s: {}",
                    label,
                    project_id,
                    frame_number,
                    attempt,
                    attempts,
                    wait,
                    str(exc)[:160].replace("\n", " "),
                )
                await asyncio.sleep(wait)
                continue
            raise
    assert last is not None
    raise last


def _op_frame_shot(op: dict[str, Any]) -> tuple[int, int]:
    try:
        frame = int(op.get("frame_number") or 0)
    except (TypeError, ValueError):
        frame = 0
    if str(op.get("slot") or "").strip().lower() == "parent":
        return frame, 0
    try:
        shot = int(op.get("shot") or 1)
    except (TypeError, ValueError):
        shot = 1
    return frame, (2 if shot == 2 else 1)


def order_montage_pending_ops(ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Покрытие → картинки → видео. Чужие типы — в конец."""
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for op in ops:
        marker = json.dumps(op, ensure_ascii=False, sort_keys=True, default=str)
        if marker in seen:
            continue
        seen.add(marker)
        unique.append(op)
    coverage: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    for op in unique:
        t = str(op.get("type") or "").strip()
        if t in COVERAGE_OP_TYPES:
            coverage.append(op)
        elif t in _IMAGE_OP_TYPES:
            images.append(op)
        elif t in _VIDEO_OP_TYPES:
            videos.append(op)
        else:
            other.append(op)
    images.sort(key=_op_frame_shot)
    videos.sort(key=_op_frame_shot)
    return coverage + images + videos + other


def waves_parent_then_child(
    frame_numbers: list[int],
    parent_of: dict[int, int | None],
) -> list[list[int]]:
    """Сначала кадры без родителя в этой пачке, потом их дети.

    Если родитель уже есть и его нет в очереди — ребёнок идёт сразу.
    Если родитель тоже генерируется в этой пачке — ждём волну родителя.
    """
    remaining = list(dict.fromkeys(int(n) for n in frame_numbers))
    in_batch = set(remaining)
    waves: list[list[int]] = []
    while remaining:
        ready: list[int] = []
        blocked: list[int] = []
        remaining_set = set(remaining)
        for fr in remaining:
            parent = parent_of.get(fr)
            if parent is not None and parent in in_batch and parent != fr and parent in remaining_set:
                blocked.append(fr)
            else:
                ready.append(fr)
        if not ready:
            ready = blocked
            blocked = []
        waves.append(ready)
        remaining = blocked
    return waves


async def coverage_parent_map(project_id: int) -> dict[int, int | None]:
    """frame_number → still-родитель, если кадр вешает PNG родителя."""
    from app.services.vo_shot_expand import find_coverage_parent_frame, uses_parent_still

    async with session_scope() as session:
        frames = list(
            (
                await session.execute(
                    select(Frame).where(Frame.project_id == int(project_id)).order_by(Frame.number.asc())
                )
            )
            .scalars()
            .all()
        )
        mapping: dict[int, int | None] = {}
        for fr in frames:
            num = int(fr.number)
            if not uses_parent_still(fr):
                mapping[num] = None
                continue
            parent = find_coverage_parent_frame(frames, fr)
            if parent is None or int(parent.number) == num:
                mapping[num] = None
            else:
                mapping[num] = int(parent.number)
        return mapping


def failed_parent_skip_reason(
    frame: int,
    parent_of: dict[int, int | None] | None,
    failed_frames: set[int],
) -> str | None:
    """Если предок в этой пачке уже упал — ребёнка не гоняем."""
    if not parent_of or not failed_frames:
        return None
    seen: set[int] = set()
    cur = parent_of.get(int(frame))
    while cur is not None and cur not in seen:
        if cur == int(frame):
            break
        if cur in failed_frames:
            return f"пропуск: родительский кадр {cur} не применился"
        seen.add(cur)
        cur = parent_of.get(cur)
    return None


def group_ops_by_frame(
    ops: list[dict[str, Any]],
) -> list[tuple[int, list[dict[str, Any]]]]:
    """Кадры по возрастанию; внутри кадра ops уже отсортированы shot1→shot2."""
    by_frame: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for op in ops:
        fr, _ = _op_frame_shot(op)
        by_frame[fr].append(op)
    out: list[tuple[int, list[dict[str, Any]]]] = []
    for fr in sorted(by_frame.keys()):
        group = sorted(by_frame[fr], key=_op_frame_shot)
        out.append((fr, group))
    return out


def _montage_apply_parallel(project: Project) -> int:
    """Сколько одновременных кадров.

    meta.outsee_streams / img_streams — если заданы;
    иначе CREATE_MAX_PARALLEL_OUTSEE (как Studio Create), не IMG_MAX_STREAMS=1.
    """
    from app.services.create_jobs import max_parallel
    from app.services.img_streams import META_KEY, META_KEY_ALIAS

    meta = project.meta if isinstance(project.meta, dict) else {}
    n = get_img_streams(project) if META_KEY_ALIAS in meta or META_KEY in meta else max_parallel("outsee")
    if n <= 0:
        return 1
    return max(1, min(4, n))


async def _finalize_image_with_retry(
    project_id: int,
    prep: Any,
    new_path: Path,
    board: dict[str, Any],
) -> dict[str, Any]:
    last: BaseException | None = None
    for attempt in range(1, 8):
        try:
            async with session_scope() as session:
                project = await session.get(Project, project_id)
                if project is None:
                    raise RuntimeError(f"проект #{project_id} не найден")
                return await finalize_image_regen(session, project, prep, new_path, board=board)
        except Exception as exc:  # noqa: BLE001
            last = exc
            if _is_sqlite_locked(exc) and attempt < 7:
                wait = min(2.0 * attempt, 10.0)
                logger.warning(
                    "montage finalize image #{} F{} locked ({}/7), wait {:.1f}s",
                    project_id,
                    prep.frame_number,
                    attempt,
                    wait,
                )
                await asyncio.sleep(wait)
                continue
            raise
    assert last is not None
    raise last


async def _finalize_video_with_retry(
    project_id: int,
    prep: Any,
    new_path: Path,
    board: dict[str, Any],
) -> dict[str, Any]:
    last: BaseException | None = None
    for attempt in range(1, 8):
        try:
            async with session_scope() as session:
                project = await session.get(Project, project_id)
                if project is None:
                    raise RuntimeError(f"проект #{project_id} не найден")
                return await finalize_video_regen(session, project, prep, new_path, board=board)
        except Exception as exc:  # noqa: BLE001
            last = exc
            if _is_sqlite_locked(exc) and attempt < 7:
                wait = min(2.0 * attempt, 10.0)
                logger.warning(
                    "montage finalize video #{} F{} locked ({}/7), wait {:.1f}s",
                    project_id,
                    prep.frame_number,
                    attempt,
                    wait,
                )
                await asyncio.sleep(wait)
                continue
            raise
    assert last is not None
    raise last


def _fit_shot_prompt_to_limit(
    prompt: str, state: dict[str, Any], card: dict[str, Any]
) -> str:
    """Fit the final prompt into 4900 while keeping the code-owned reference suffix."""
    from app.services.plan_cinema.direct_prompt_node import LIMIT
    from app.services.plan_cinema.prompt_blocks import (
        normalize_prompt_text,
        prompt_body,
        prompt_suffix,
    )

    final = normalize_prompt_text(prompt, state, card)
    if len(final) <= LIMIT:
        return final
    suffix = prompt_suffix(state, card)
    body = prompt_body(final, state, card)
    if body is None:
        body = final
        if suffix and body.endswith(suffix):
            body = body[: -len(suffix)].rstrip()
    budget = LIMIT - len(suffix) - (1 if suffix else 0)
    if budget < 80:
        raise ValueError(
            f"Промт {len(final)} > {LIMIT}; хвост референсов не помещается"
        )
    head = body.strip()
    if len(head) > budget:
        cut = head[:budget]
        for sep in ("\n\n", "\n", ". ", "; ", " "):
            pos = cut.rfind(sep)
            if pos >= int(budget * 0.5):
                cut = cut[: pos + len(sep)]
                break
        head = cut.rstrip()
    result = normalize_prompt_text(head, state, card)
    logger.warning(
        "montage prompt fitted: {} -> {} chars (limit {})",
        len(final), len(result), LIMIT,
    )
    return result


async def _repair_overlong_shot_prompt(
    project_id: int,
    *,
    frame_number: int,
    shot_card_id: str,
    is_end: bool,
) -> None:
    """Shorten a prompt saved above the hard limit so the AI-change button can run."""
    from app.services.plan_cinema.direct_prompt_node import LIMIT

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        frame = await _frame_by_number(session, project.id, frame_number)
        if frame is None:
            return
        attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
        card = next(
            (
                c
                for c in (attrs.get("кадры") or [])
                if isinstance(c, dict) and str(c.get("id") or "").strip() == shot_card_id
            ),
            None,
        )
        if card is None:
            return
        image_prompt = card.get("image_prompt")
        state = (
            image_prompt.get("end" if is_end else "start")
            if isinstance(image_prompt, dict)
            else None
        )
        current = str((state or {}).get("prompt") or "")
    if len(current) <= LIMIT:
        return
    logger.warning(
        "montage prompt auto-repair: pid={} F{} {} len={}",
        project_id, frame_number, shot_card_id, len(current),
    )
    await _save_shot_ai_change_prompt(
        project_id,
        frame_number=frame_number,
        shot_card_id=shot_card_id,
        is_end=is_end,
        new_prompt=current,
    )


async def _save_shot_ai_change_prompt(
    project_id: int,
    *,
    frame_number: int,
    shot_card_id: str,
    is_end: bool,
    new_prompt: str,
    expected_prompt: str | None = None,
    reference_snapshot: Any = None,
) -> None:
    """Записать переписанный промт в карточку ровно выбранного шота (S1-K1 / -END)."""
    from app.services.plan_cinema.apply import write_scene_attrs
    from app.web.routers.project_ops import _set_shot_prompt

    async def _save() -> None:
        async with session_scope() as session:
            project = await session.get(Project, project_id)
            if project is None:
                raise RuntimeError(f"проект #{project_id} не найден")
            frame = await _frame_by_number(session, project.id, frame_number)
            if frame is None:
                raise RuntimeError(f"кадр {frame_number} не найден")
            attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
            cards = [dict(c) for c in (attrs.get("кадры") or []) if isinstance(c, dict)]
            card = next(
                (c for c in cards if str(c.get("id") or "").strip() == shot_card_id),
                None,
            )
            if card is None:
                raise RuntimeError(f"шот {shot_card_id} не найден в кадре")
            if reference_snapshot is not None:
                from app.services.montage_prompt_change_refs import resolve_shot_change_inputs

                current_prompt, current_refs = await resolve_shot_change_inputs(
                    session, project, card, is_end=is_end,
                )
                if current_prompt != expected_prompt:
                    raise RuntimeError("Описание изменения: промт изменился; повторите действие")
                reference_snapshot.assert_current(current_refs)
            try:
                text_to_save = new_prompt
                if reference_snapshot is not None and isinstance(card.get("image_prompt"), dict):
                    import json
                    from copy import deepcopy

                    from app.services.plan_cinema.prompt_blocks import prompt_body

                    derived = deepcopy(card["image_prompt"]["end" if is_end else "start"])
                    derived["reference_descriptions"] = [
                        row["description"] for row in json.loads(reference_snapshot.manifest)
                    ]
                    body = prompt_body(new_prompt, derived, card)
                    if body is not None:
                        text_to_save = body
                image_prompt = card.get("image_prompt")
                if isinstance(image_prompt, dict):
                    state = image_prompt.get("end" if is_end else "start")
                    if isinstance(state, dict):
                        text_to_save = _fit_shot_prompt_to_limit(
                            text_to_save, state, card
                        )
                _set_shot_prompt(card, text_to_save, end=is_end)
            except ValueError as exc:
                raise RuntimeError(str(exc)) from exc
            await write_scene_attrs(session, project, str(frame.uuid), {"кадры": cards})

    await _call_with_sqlite_retry(
        _save,
        project_id=project_id,
        frame_number=frame_number,
        label="save shot ai change prompt",
    )


async def _regen_shot_image_for_ai_change(
    project_id: int,
    *,
    frame_number: int,
    target_id: str,
    reference_snapshot: Any = None,
) -> Path:
    """Перерисовать картинку шота по уже сохранённому промту (как ручка shot-image-regen)."""
    from app.services.plan_cinema import shots_render

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            raise RuntimeError(f"проект #{project_id} не найден")
        try:
            options = {"reference_snapshot": reference_snapshot} if reference_snapshot is not None else {}
            _target_id, path = await shots_render.regenerate_shot_image(
                session, project, frame_number=frame_number, shot_id=target_id, **options,
            )
        except (
            shots_render.ShotTargetError,
            shots_render.ShotReferenceError,
            ValueError,
        ) as exc:
            raise RuntimeError(str(exc)) from exc
        return path


async def _run_op_with_short_sessions(
    project_id: int,
    op: dict[str, Any],
    board: dict[str, Any],
) -> dict[str, Any]:
    """Чтение БД → (GPT для ИИзменение вне сессии) → Outsee → запись."""
    op_type = str(op.get("type") or "").strip()
    frame_number = int(op["frame_number"])
    shot = int(op.get("shot") or 1)

    if op_type in ("image_ai_change_shot", "image_free_describe") and str(
        op.get("shot_id") or ""
    ).strip():
        from app.services.plan_cinema import shots_render

        try:
            repair_card_id, repair_is_end = shots_render.normalize_shot_phase(
                str(op.get("shot_id") or "").strip()
            )
        except ValueError:
            repair_card_id = ""
        if repair_card_id:
            await _repair_overlong_shot_prompt(
                project_id,
                frame_number=frame_number,
                shot_card_id=repair_card_id,
                is_end=repair_is_end,
            )

    ai_kind: str | None = None
    ai_voiceover = ""
    ai_master_path: Path | None = None
    ai_master_variant = ""
    ai_db_card_path: Path | None = None
    ai_project: Any = None
    ai_instruction = ""
    ai_action = ""
    ai_current_prompt = ""
    ai_shot_card_id = ""
    ai_shot_target_id = ""
    ai_shot_is_end = False
    reference_snapshot: Any = None
    ai_legacy_source_prompt = ""
    prep: Any = None

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            raise RuntimeError(f"проект #{project_id} не найден")

        if op_type in COVERAGE_OP_TYPES:
            return await apply_coverage_op(session, project, op)

        if op_type == "image_regen_shot":
            from app.services.plan_cinema import shots_render

            shot_id = str(op.get("shot_id") or "").strip()
            if not shot_id:
                raise RuntimeError("image_regen_shot без shot_id")
            target_id, path = await shots_render.regenerate_shot_image(
                session, project, frame_number=frame_number, shot_id=shot_id
            )
            return {
                "ok": True,
                "frame_number": frame_number,
                "shot": shot,
                "shot_id": target_id,
                "path": str(path),
                "op": op,
            }

        if op_type == "image_ai_change_shot" or (
            op_type == "image_free_describe" and str(op.get("shot_id") or "").strip()
        ):
            from app.services.plan_cinema import shots_render

            raw_shot_id = str(op.get("shot_id") or "").strip()
            if not raw_shot_id:
                raise RuntimeError("image_ai_change_shot без shot_id")
            try:
                card_id, is_end = shots_render.normalize_shot_phase(raw_shot_id)
            except ValueError as exc:
                raise RuntimeError(str(exc)) from exc
            ai_shot_card_id = card_id
            ai_shot_is_end = is_end
            ai_shot_target_id = f"{card_id}-END" if is_end else card_id
            shot = 2 if is_end else 1
            fr = await _frame_by_number(session, project.id, frame_number)
            if fr is None:
                raise RuntimeError(f"кадр {frame_number} не найден")
            attrs = fr.attrs if isinstance(fr.attrs, dict) else {}
            card = next(
                (
                    dict(c)
                    for c in (attrs.get("кадры") or [])
                    if isinstance(c, dict) and str(c.get("id") or "").strip() == card_id
                ),
                None,
            )
            if card is None:
                raise RuntimeError(f"шот {card_id} не найден в кадре")
            if op_type == "image_free_describe":
                from app.services.montage_prompt_change_refs import (
                    freeze_prompt_change_refs,
                    resolve_shot_change_inputs,
                )

                ai_current_prompt, current_refs = await resolve_shot_change_inputs(
                    session, project, card, is_end=is_end,
                )
                reference_snapshot = freeze_prompt_change_refs(
                    current_refs, Path(tempfile.mkdtemp(prefix="prompt_change_refs_")), frame=fr,
                    descriptions=(
                        ((card.get("image_prompt") or {}).get("end" if is_end else "start") or {})
                        .get("reference_descriptions") or []
                    ),
                )
            ai_kind = "image"
            # Карточка ровно этого шота: его закадр и действие, а не кадр целиком.
            ai_voiceover = str(card.get("закадр") or "").strip() or (fr.voiceover_text or "")
            ai_instruction = str(op.get("instruction") or "").strip()
            ai_action = str(card.get("действие") or card.get("action") or "").strip()
            if not ai_action:
                from app.services.montage_board import _action_for_frame

                ai_action = _action_for_frame(fr, shot=shot)
            ai_master_path, ai_master_variant = load_img_pr_master(project)
            ai_db_card_path = write_ai_change_db_card(
                project,
                fr,
                Path(tempfile.mkdtemp(prefix="ai_change_shot_db_")),
                shot=shot,
                shot_id=ai_shot_target_id,
            )
            ai_project = SimpleNamespace(
                id=project.id,
                meta=getattr(project, "meta", None),
            )
        elif op_type in ("image_ai_change", "video_ai_change", "image_free_describe"):
            fr = await _frame_by_number(session, project.id, frame_number)
            if fr is None:
                raise RuntimeError(f"кадр {frame_number} не найден")
            ai_kind = (
                "image"
                if op_type in ("image_ai_change", "image_free_describe")
                else "video"
            )
            ai_voiceover = fr.voiceover_text or ""
            if op_type == "image_free_describe":
                from app.services.montage_prompt_change_refs import freeze_prompt_change_refs

                ai_legacy_source_prompt = await resolve_image_prompt(session, project, fr, shot)
                # same_prompt resolves the actual generation attachments without publishing a prompt.
                prep = await prepare_image_regen(
                    session, project, frame_number, shot=shot, mode="same_prompt",
                    board=board, slot=str(op.get("slot") or ""),
                )
                from app.services.montage_prompt_change_refs import resolve_legacy_change_inputs

                ai_current_prompt, effective_refs = await resolve_legacy_change_inputs(
                    session, project, fr, shot=shot,
                )
                prep.prompt_text, prep.refs = ai_current_prompt, effective_refs
                reference_snapshot = freeze_prompt_change_refs(
                    effective_refs, Path(tempfile.mkdtemp(prefix="prompt_change_refs_")), frame=fr,
                )
            if ai_kind == "image":
                ai_master_path, ai_master_variant = load_img_pr_master(project)
            else:
                from app.services.montage_ai_change import load_anim_pr_master

                ai_master_path, ai_master_variant = load_anim_pr_master(project)
            ai_db_card_path = write_ai_change_db_card(
                project,
                fr,
                Path(tempfile.mkdtemp(prefix="ai_change_db_")),
                shot=shot,
            )
            ai_project = SimpleNamespace(
                id=project.id,
                meta=getattr(project, "meta", None),
            )
            ai_instruction = str(op.get("instruction") or op.get("correction") or "").strip()
            from app.services.montage_board import _action_for_frame

            ai_action = _action_for_frame(fr, shot=shot)
        elif op_type in (
            "image_regen",
            "image_regen_prompt",
            "image_regen_correction",
        ):
            mode = "same_prompt"
            if op_type == "image_regen_prompt":
                mode = "edit_prompt"
            elif op_type == "image_regen_correction":
                mode = "correction"
            pinned = str(op.get("prompt") or "").strip()
            prep = await prepare_image_regen(
                session,
                project,
                frame_number,
                shot=shot,
                mode=mode,
                new_prompt=str(op.get("prompt") or ""),
                correction=str(op.get("correction") or op.get("prompt") or ""),
                board=board,
                pinned_prompt=pinned if op_type == "image_regen" and pinned else None,
                slot=str(op.get("slot") or ""),
            )
        elif op_type in ("video_regen", "video_regen_prompt"):
            mode = "edit_prompt" if op_type == "video_regen_prompt" else "same_prompt"
            prep = await prepare_video_regen(
                session,
                project,
                frame_number,
                shot=shot,
                mode=mode,
                new_prompt=str(op.get("prompt") or ""),
                board=board,
            )
        else:
            raise RuntimeError(f"неизвестная операция: {op_type}")

    if ai_kind is not None:
        new_prompt = await rewrite_prompt_via_gpt(
            voiceover_text=ai_voiceover,
            kind=ai_kind,  # type: ignore[arg-type]
            project_id=project_id,
            project=ai_project,
            img_pr_path=ai_master_path,
            img_pr_variant=ai_master_variant,
            db_card_path=ai_db_card_path,
            image_prompt=ai_current_prompt,
            instruction=ai_instruction,
            action=ai_action,
            # «Редакция рассуждением» шота — всегда с повышенным уровнем
            # рассуждений, независимо от того, что пришло в op.
            reasoning=(
                True
                if op_type == "image_ai_change_shot"
                else bool(op.get("reasoning"))
            ),
            rewrite_mode=(
                "free_describe"
                if op_type == "image_free_describe"
                else "ai_change"
            ),
            suppress_batch=(op_type == "image_ai_change_shot"),
            **({
                "reference_paths": reference_snapshot.files,
                "reference_manifest": reference_snapshot.manifest,
            } if reference_snapshot is not None else {}),
        )

        if ai_shot_card_id:
            # Сначала сохраняем промт в карточку шота и коммитим: только после
            # этого платный реген рисует именно новый текст. Ошибка регена
            # оставит новый промт при старой картинке (op уйдёт в ошибку).
            await _save_shot_ai_change_prompt(
                project_id,
                frame_number=frame_number,
                shot_card_id=ai_shot_card_id,
                is_end=ai_shot_is_end,
                new_prompt=new_prompt,
                **({
                    "expected_prompt": ai_current_prompt,
                    "reference_snapshot": reference_snapshot,
                } if reference_snapshot is not None else {}),
            )
            await _regen_shot_image_for_ai_change(
                project_id,
                frame_number=frame_number,
                target_id=ai_shot_target_id,
                **({"reference_snapshot": reference_snapshot} if reference_snapshot is not None else {}),
            )
            # Без path: фронт по highlight+refresh_board перечитает доску и
            # покажет и новый промт, и новую картинку (URL с v=mtime).
            return {
                "ok": True,
                "frame_number": frame_number,
                "shot": shot,
                "shot_id": ai_shot_target_id,
                "highlight": f"{frame_number}:shot:{ai_shot_target_id}",
                "op": op,
            }

        async def _prepare_after_gpt():
            async with session_scope() as session:
                project = await session.get(Project, project_id)
                if project is None:
                    raise RuntimeError(f"проект #{project_id} не найден")
                if op_type == "image_free_describe" and reference_snapshot is not None:
                    from app.services.montage_board_regen import _persist_image_prompt

                    current_frame = await _frame_by_number(session, project_id, frame_number)
                    if current_frame is None:
                        raise RuntimeError(f"кадр {frame_number} не найден")
                    current_prompt = await resolve_image_prompt(session, project, current_frame, shot)
                    if current_prompt != ai_legacy_source_prompt:
                        raise RuntimeError("Описание изменения: промт изменился; повторите действие")
                    from app.services.montage_prompt_change_refs import resolve_legacy_change_inputs

                    _current_text, current_refs = await resolve_legacy_change_inputs(
                        session, project, current_frame, shot=shot,
                    )
                    reference_snapshot.assert_current(current_refs)
                    await _persist_image_prompt(session, project, current_frame, shot, new_prompt)
                    prep.prompt_text = new_prompt
                    prep.refs = reference_snapshot.files
                    return prep
                if ai_kind == "image":
                    return await prepare_image_regen(
                        session,
                        project,
                        frame_number,
                        shot=shot,
                        mode="edit_prompt",
                        new_prompt=new_prompt,
                        correction="",
                        board=board,
                        ref_person_ids=character_ids_from_prompt(new_prompt),
                        slot=str(op.get("slot") or ""),
                    )
                return await prepare_video_regen(
                    session,
                    project,
                    frame_number,
                    shot=shot,
                    mode="edit_prompt",
                    new_prompt=new_prompt,
                    board=board,
                )

        prep = await _call_with_sqlite_retry(
            _prepare_after_gpt,
            project_id=project_id,
            frame_number=frame_number,
            label="prepare ai_change",
        )

    assert prep is not None

    # Слот общий с Create/img/video — не долбим Outsee сверх лимита потоков.
    async with acquire_image_slot():
        if op_type.startswith("image"):
            try:
                new_path = await execute_image_regen(prep)
            except Exception as exc:  # noqa: BLE001
                if _ready_local_asset(prep.file_path, min_bytes=_READY_IMAGE_BYTES):
                    logger.warning(
                        "montage apply #{} image frame {} shot {}: "
                        "execute failed but file ready — finalize: {}",
                        project_id,
                        frame_number,
                        shot,
                        exc,
                    )
                    new_path = prep.file_path
                else:
                    raise
            return await _finalize_image_with_retry(project_id, prep, new_path, board)

        try:
            new_path = await execute_video_regen(prep)
        except Exception as exc:  # noqa: BLE001
            if _ready_local_asset(prep.file_path, min_bytes=_READY_VIDEO_BYTES):
                logger.warning(
                    "montage apply #{} video frame {} shot {}: execute failed but file ready — finalize: {}",
                    project_id,
                    frame_number,
                    shot,
                    exc,
                )
                new_path = prep.file_path
            else:
                raise
        return await _finalize_video_with_retry(project_id, prep, new_path, board)


async def _run_ops_phase(
    *,
    project_id: int,
    phase_indices: list[int],
    all_ops: list[dict[str, Any]],
    board: dict[str, Any],
    parallel: int,
    op_status: list[str | None],
    results: list[dict[str, Any]],
    errors: list[str],
    on_progress: ProgressCb | None,
    phase_label: str,
    parent_of: dict[int, int | None] | None = None,
) -> None:
    """Одна фаза: кадры параллельно до N; внутри кадра shot1 → shot2 строго."""
    if not phase_indices:
        return

    by_frame: dict[int, list[int]] = defaultdict(list)
    for idx in phase_indices:
        fr, _ = _op_frame_shot(all_ops[idx])
        by_frame[fr].append(idx)
    for fr in by_frame:
        by_frame[fr].sort(key=lambda i: _op_frame_shot(all_ops[i]))

    frames = sorted(by_frame.keys())
    waves = waves_parent_then_child(frames, parent_of) if parent_of else [frames]
    logger.info(
        "montage apply #{} phase={} frames={} ops={} parallel={} waves={}",
        project_id,
        phase_label,
        len(frames),
        len(phase_indices),
        parallel,
        [len(w) for w in waves],
    )

    meta_lock = asyncio.Lock()
    total = len(all_ops)

    def _pending_snapshot() -> list[dict[str, Any]]:
        return [all_ops[i] for i, st in enumerate(op_status) if st != "ok"]

    async def _finish_op(idx: int, ok: bool, result: dict[str, Any]) -> None:
        async with meta_lock:
            op_status[idx] = "ok" if ok else "fail"
            if ok:
                results.append(result)
                highlight = result.get("highlight")
                if highlight:
                    add_highlight(board, str(highlight))
                    clear_failed_highlight(board, str(highlight))
            else:
                errors.append(str(result.get("error") or "error"))
                results.append(result)
                fail_key = slot_key_from_op(all_ops[idx])
                if not fail_key and isinstance(result.get("op"), dict):
                    fail_key = slot_key_from_op(result.get("op"))
                if fail_key:
                    add_failed_highlight(board, fail_key)
            board["pending_ops"] = _pending_snapshot()
            async with session_scope() as session:
                project = await session.get(Project, project_id)
                if project is not None:
                    set_montage_meta(project, board)
                    await session.commit()
            if on_progress is not None:
                await on_progress(len(results), max(total, 1), result)

    def _failed_frame_set() -> set[int]:
        out: set[int] = set()
        for i, st in enumerate(op_status):
            if st != "fail":
                continue
            fr, _ = _op_frame_shot(all_ops[i])
            out.add(fr)
        return out

    async def _frame_worker(frame: int) -> None:
        skip = failed_parent_skip_reason(frame, parent_of, _failed_frame_set())
        if skip:
            logger.warning(
                "montage apply #{} skip child frame {}: {}",
                project_id,
                frame,
                skip,
            )
            for idx in by_frame[frame]:
                await _finish_op(idx, False, {"ok": False, "error": skip, "op": all_ops[idx]})
            return
        # Shot1 → shot2 строго подряд внутри кадра.
        for idx in by_frame[frame]:
            op = all_ops[idx]
            try:
                result = await _run_op_with_short_sessions(project_id, op, board)
                await _finish_op(idx, True, result)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                logger.warning(
                    "montage apply #{} op {} failed: {}",
                    project_id,
                    op,
                    msg,
                )
                await _finish_op(idx, False, {"ok": False, "error": msg, "op": op})

    sem = asyncio.Semaphore(max(1, parallel))

    async def _guarded(frame: int) -> None:
        async with sem:
            await _frame_worker(frame)

    for wave in waves:
        await asyncio.gather(*(_guarded(fr) for fr in wave))


async def apply_montage_board(
    session: AsyncSession,
    project: Project,
    *,
    video_trims: dict[str, dict[str, float]] | None = None,
    pending_ops: list[dict[str, Any]] | None = None,
    on_progress: ProgressCb | None = None,
) -> dict[str, Any]:
    board = montage_meta(project)
    if video_trims is not None:
        board["video_trims"] = video_trims
    ops = order_montage_pending_ops(list(pending_ops or board.get("pending_ops") or []))
    # Не стираем прошлые зелёные слоты — иначе после следующего apply
    # «слетают» все ранее применённые правки в UI. Чистим только failed
    # у слотов этой очереди (их снова добавят при ошибке).
    for op in ops:
        key = slot_key_from_op(op)
        if key:
            clear_failed_highlight(board, key)

    results: list[dict[str, Any]] = []
    errors: list[str] = []

    project_id = int(project.id)
    parallel = _montage_apply_parallel(project)

    coverage_indices = [i for i, o in enumerate(ops) if str(o.get("type") or "") in COVERAGE_OP_TYPES]
    image_indices = [i for i, o in enumerate(ops) if str(o.get("type") or "") in _IMAGE_OP_TYPES]
    video_indices = [i for i, o in enumerate(ops) if str(o.get("type") or "") in _VIDEO_OP_TYPES]
    other_indices = [
        i
        for i, o in enumerate(ops)
        if str(o.get("type") or "") not in _IMAGE_OP_TYPES
        and str(o.get("type") or "") not in _VIDEO_OP_TYPES
        and str(o.get("type") or "") not in COVERAGE_OP_TYPES
    ]

    logger.info(
        "montage apply #{}: {} coverage + {} image + {} video + {} other, parallel={}",
        project_id,
        len(coverage_indices),
        len(image_indices),
        len(video_indices),
        len(other_indices),
        parallel,
    )

    # Commit trim/highlights до долгих Outsee — не держим write-txn.
    board["pending_ops"] = list(ops)
    set_montage_meta(project, board)
    await session.flush()
    await session.commit()

    op_status: list[str | None] = [None] * len(ops)

    await _run_ops_phase(
        project_id=project_id,
        phase_indices=coverage_indices,
        all_ops=ops,
        board=board,
        parallel=parallel,
        op_status=op_status,
        results=results,
        errors=errors,
        on_progress=on_progress,
        phase_label="coverage",
    )
    # После coverage роли актуальны: ребёнок ждёт родителя только если тот
    # тоже в этой пачке. Уже готовый родитель на диске детей не блокирует.
    parent_of = await coverage_parent_map(project_id) if image_indices or video_indices else None
    await _run_ops_phase(
        project_id=project_id,
        phase_indices=image_indices,
        all_ops=ops,
        board=board,
        parallel=parallel,
        op_status=op_status,
        results=results,
        errors=errors,
        on_progress=on_progress,
        phase_label="images",
        parent_of=parent_of,
    )
    await _run_ops_phase(
        project_id=project_id,
        phase_indices=video_indices,
        all_ops=ops,
        board=board,
        parallel=parallel,
        op_status=op_status,
        results=results,
        errors=errors,
        on_progress=on_progress,
        phase_label="videos",
        parent_of=parent_of,
    )
    await _run_ops_phase(
        project_id=project_id,
        phase_indices=other_indices,
        all_ops=ops,
        board=board,
        parallel=1,
        op_status=op_status,
        results=results,
        errors=errors,
        on_progress=on_progress,
        phase_label="other",
        parent_of=parent_of,
    )

    remaining = [ops[i] for i, st in enumerate(op_status) if st != "ok"]
    board["pending_ops"] = remaining
    touch_applied(board)
    set_montage_meta(project, board)
    await session.flush()
    await session.commit()

    return {
        "ok": not errors,
        "results": results,
        "errors": errors,
        "meta": public_board_meta(board),
    }
