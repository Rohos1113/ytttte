"""Операции проекта для веб-студии: xlsx, ассеты, пауза, сброс шага."""

from __future__ import annotations

import io
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import commit_with_retry
from app.models import Artifact, ArtifactKind, Frame, Project
from app.services.chatgpt_xlsx import sync_project_xlsx
from app.services.event_bus import publish_project_event
from app.services.project_control import pause_project as pause_project_svc
from app.services.project_control import resume_project as resume_project_svc
from app.services.project_control import stop_project_running
from app.services.reset_step import reset_step
from app.services.run_sync import (
    _get_default_workflow_id,
    ensure_run_for_project,
    reset_nodes_from_step,
    sync_run_for_project,
)
from app.settings import settings
from app.storage import ProjectSheet
from app.web.deps import get_session
from app.web.project_dto import project_to_detail
from app.web.schemas import ProjectDetail

router = APIRouter(prefix="/projects", tags=["project-ops"])


class RegenerateWithPromptBody(BaseModel):
    """Тело «перегенерировать»: полный новый промт от агента проверки.

    Пусто — прежнее поведение: перерисовать тем, что уже сохранено в
    карточке/артефакте. Заданный промт сохраняется до генерации, чтобы отказ
    провайдера не потерял правку.
    """

    prompt: str | None = None



def _project_or_404(project: Project | None) -> Project:
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return project


@router.post("/{project_id}/pause", response_model=ProjectDetail)
async def pause_project(project_id: int, session: AsyncSession = Depends(get_session)) -> Project:
    p = _project_or_404(await session.get(Project, project_id))
    await pause_project_svc(session, p)
    await commit_with_retry(session)
    await sync_run_for_project(project_id)
    await session.refresh(p)
    await publish_project_event(project_id, event_type="project_updated", payload={"paused": True})
    return p


@router.post("/{project_id}/resume", response_model=ProjectDetail)
async def resume_project(project_id: int, session: AsyncSession = Depends(get_session)) -> Project:
    p = _project_or_404(await session.get(Project, project_id))
    await resume_project_svc(session, p)
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(project_id, event_type="project_updated", payload={"resumed": True})
    return p


@router.post("/{project_id}/continue")
async def continue_project(
    project_id: int,
    action_operator: str | None = Header(default=None, alias="X-Action-Layer-Operator"),
    action_plan: str | None = Header(default=None, alias="X-Action-Layer-Plan"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Снять stop/паузу и продвинуть проект на следующий шаг (если *_ready).

    «Продолжить» от задачи чата номер очереди чата не забирает; от человека — забирает.
    """
    from app.orchestrator.auto_advance import continue_project_pipeline
    from app.services.action_layer.chat_caller import is_chat_caller

    p = _project_or_404(await session.get(Project, project_id))
    by_chat = await is_chat_caller(action_operator, action_plan)
    info = await continue_project_pipeline(session, p, bot=None, by_human=not by_chat)
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"continue": True, **info},
    )
    return {"project": project_to_detail(p), **info}


@router.post("/{project_id}/stop")
async def stop_project(project_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    # Сначала проект под RLS арендатора: чужой id — 404 без ключа стопа и без
    # отмены задач этого процесса. Затем сразу cancel advance/GPT — до ожиданий
    # базы ниже (первый клик ⏹).
    from app.services.step_cancel import request_stop

    p = _project_or_404(await session.get(Project, project_id))
    request_stop(project_id)
    info = await stop_project_running(session, p)
    if not info["ok"]:
        raise HTTPException(status_code=400, detail=info["message"])
    await commit_with_retry(session)
    await sync_run_for_project(project_id)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"stopped": True, "message": info["message"]},
    )
    return {
        "project": project_to_detail(p),
        "message": info["message"],
        "generation_still_active": info["generation_still_active"],
        "xlsx_stopped": info["xlsx_stopped"],
    }


@router.post("/{project_id}/finish/images")
async def finish_missing_images(project_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    """Доделка картинок: frame_NNN_*.png без файла → generating_images."""
    from app.services.finish_missing import trigger_finish_missing_images

    p = _project_or_404(await session.get(Project, project_id))
    info = await trigger_finish_missing_images(session, p)
    await sync_run_for_project(project_id, session=session)
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"finish_missing": "images", **info},
    )
    return {**info, "project": project_to_detail(p)}


@router.post("/{project_id}/finish/animation-prompts")
async def resume_animation_prompts(project_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    """Догонка промтов анимации: plan R48 → БД → generating_animation_prompts."""
    from app.services.finish_missing import trigger_resume_animation_prompts

    p = _project_or_404(await session.get(Project, project_id))
    info = await trigger_resume_animation_prompts(session, p)
    await sync_run_for_project(project_id, session=session)
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"finish_missing": "animation_prompts", **info},
    )
    return {**info, "project": project_to_detail(p)}


@router.post("/{project_id}/finish/videos")
async def finish_missing_videos(project_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    """Доделка видео: clip_NNN_*.mp4 без файла → generating_videos."""
    from app.services.finish_missing import trigger_finish_missing_videos

    p = _project_or_404(await session.get(Project, project_id))
    info = await trigger_finish_missing_videos(session, p)
    await sync_run_for_project(project_id, session=session)
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"finish_missing": "videos", **info},
    )
    return {**info, "project": project_to_detail(p)}


@router.post("/{project_id}/mass-lanes/parse-topics")
async def parse_mass_topics_xlsx(
    project_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Парсит любой xlsx (построчно темы) и сохраняет очередь на родителе (правило B)."""
    import tempfile

    from app.services.mass_factory import apply_topics_upload
    from app.storage.mass_topics import parse_topics_xlsx

    parent = _project_or_404(await session.get(Project, project_id))
    suffix = Path(file.filename or "topics.xlsx").suffix or ".xlsx"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="пустой файл")
        tmp_path.write_bytes(content)
        try:
            topics = parse_topics_xlsx(tmp_path)
        except Exception as exc:
            logger.warning("mass-lanes/parse-topics: parse failed for #{}: {}", project_id, exc)
            raise HTTPException(
                status_code=400,
                detail=f"не удалось прочитать Excel: {exc}",
            ) from exc
    finally:
        tmp_path.unlink(missing_ok=True)

    if not topics:
        raise HTTPException(status_code=400, detail="в Excel не найдено тем (построчно)")

    try:
        result = await apply_topics_upload(
            session,
            parent,
            topics=topics,
            filename=file.filename or "topics.xlsx",
        )
        await commit_with_retry(session)
    except HTTPException:
        raise
    except Exception as exc:
        await session.rollback()
        logger.exception("mass-lanes/parse-topics failed for project #{}", project_id)
        raise HTTPException(
            status_code=500,
            detail=f"ошибка сохранения Excel: {exc}",
        ) from exc

    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"mass_excel_upload": result.get("count"), "revision": result.get("revision")},
    )
    return {"topics": topics, "cards": [], "count": len(topics), **result}


@router.get("/{project_id}/mass-factory/status")
async def mass_factory_status_endpoint(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.mass_factory import mass_factory_status

    parent = _project_or_404(await session.get(Project, project_id))
    return await mass_factory_status(session, parent)


@router.post("/{project_id}/mass-lanes/start")
async def start_mass_lanes(
    project_id: int,
    payload: dict,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Очередь видео: родитель-шаблон, генерация в дочерних проектах."""
    from app.services.mass_factory import start_mass_queue
    from app.web.routers.projects import _slugify

    template = _project_or_404(await session.get(Project, project_id))
    meta_template = dict(template.meta or {})
    topics: list[str] = [str(t).strip() for t in (payload.get("topics") or []) if str(t).strip()]
    if not topics:
        meta_topics = meta_template.get("mass_queue_topics") or meta_template.get("mass_excel_topics")
        if isinstance(meta_topics, list):
            topics = [str(t).strip() for t in meta_topics if str(t).strip()]
    if not topics:
        bindings = meta_template.get("excel_lane_bindings")
        if isinstance(bindings, list):
            ordered = sorted(
                [b for b in bindings if isinstance(b, dict)],
                key=lambda b: int(b.get("topic_index") or 0),
            )
            for b in ordered:
                t = str(b.get("topic") or "").strip()
                if t:
                    topics.append(t)
    try:
        result = await start_mass_queue(session, template, topics=topics or None, slugify=_slugify)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("mass-lanes/start failed for project #{}", project_id)
        raise HTTPException(status_code=500, detail=f"ошибка запуска очереди: {exc}") from exc

    await commit_with_retry(session)
    return {
        "created": [{"id": result["started_id"], "topic": result["topic"]}],
        "count": 1,
        "queue_size": result["queue_size"],
        "remaining": result["remaining"],
        "started_id": result["started_id"],
    }


@router.post("/{project_id}/steps/{step_code}/reset", response_model=ProjectDetail)
async def reset_project_step(
    project_id: int,
    step_code: str,
    session: AsyncSession = Depends(get_session),
) -> Project:
    p = _project_or_404(await session.get(Project, project_id))
    try:
        summary = await reset_step(session, p, step_code)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if summary.get("error"):
        raise HTTPException(status_code=400, detail=str(summary["error"]))
    wf_id = await _get_default_workflow_id()
    if wf_id is not None:
        await ensure_run_for_project(project_id, wf_id)
    await reset_nodes_from_step(session, project_id, step_code)
    await session.flush()
    await commit_with_retry(session)
    await session.refresh(p)
    await sync_run_for_project(project_id)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"reset_step": step_code},
    )
    return p


@router.get("/{project_id}/excel-hero")
async def get_excel_hero(project_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    """Текущее состояние excel-hero в project.meta с авто-подтяжкой из Entity.

    Реестр Entity — источник истины: архивные/инактивные карточки и коды,
    которых больше нет в реестре, выкидываются из сохранённого кэша, иначе
    счётчик персонажей показывает старые дубли (28 вместо 18).
    """
    from sqlalchemy import select

    from app.models import Entity
    from app.services.db_v2 import archived_character_codes
    from app.services.excel_characters import characters_from_entities

    p = _project_or_404(await session.get(Project, project_id))
    meta = dict(p.meta or {})
    cfg = meta.get("excel_hero") or {}
    stored = cfg.get("characters") if isinstance(cfg, dict) else None
    stored = [c for c in stored if isinstance(c, dict)] if isinstance(stored, list) else None

    ents = list(
        (
            await session.execute(
                select(Entity)
                .where(Entity.project_id == p.id, Entity.type == "character")
                .order_by(Entity.sort_key, Entity.id)
            )
        )
        .scalars()
        .all()
    )
    archived = await archived_character_codes(session, p.id)
    active = characters_from_entities(ents)
    chars: list[dict] | None = stored
    changed = False

    if stored:
        archived_filtered = [
            c for c in stored if str(c.get("id") or "").strip().lower() not in archived
        ]
        if active:
            # Entity — SoT: список и поля берём из реестра, сохраняя только
            # выбор промта (prompt_name), сделанный для того же кода.
            by_id = {str(c.get("id") or "").strip().lower(): c for c in archived_filtered}
            rebuilt: list[dict] = []
            for ch in active:
                item = ch.to_dict()
                prev = by_id.get(str(ch.id).strip().lower())
                if prev and prev.get("prompt_name") is not None:
                    item["prompt_name"] = prev.get("prompt_name")
                rebuilt.append(item)
            chars = rebuilt
        else:
            chars = archived_filtered
        changed = chars != stored

    if not chars and active:
        chars = [c.to_dict() for c in active]
        changed = True

    if changed:
        if chars:
            meta["excel_hero"] = {**(cfg if isinstance(cfg, dict) else {}), "characters": chars}
            meta["excel_hero_enabled"] = True
            if p.hero_mode == "no_hero":
                p.hero_mode = "hero"
        else:
            meta.pop("excel_hero", None)
        p.meta = meta
        await commit_with_retry(session)
    return {"loaded": bool(chars), "characters": chars or []}


@router.post("/{project_id}/excel-hero/load")
async def load_excel_hero(project_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    """Загрузить персонажей в meta['excel_hero']: Entity (SoT) → fallback Excel.

    После этого шаг hero пойдёт по excel-ветке (`_run_excel`), беря данные
    из meta, без необходимости заполнять hero_descriptions/hero_count.
    """
    from sqlalchemy import select

    from app.models import Entity
    from app.services.excel_characters import (
        characters_from_entities,
        parse_persons_sheet,
    )

    p = _project_or_404(await session.get(Project, project_id))
    ents = list(
        (
            await session.execute(
                select(Entity)
                .where(
                    Entity.project_id == p.id,
                    Entity.type == "character",
                )
                .order_by(Entity.sort_key, Entity.id)
            )
        )
        .scalars()
        .all()
    )
    chars = characters_from_entities(ents)
    source = "entity"
    if not chars:
        xlsx = p.data_dir / "project.xlsx"
        if not xlsx.exists():
            raise HTTPException(
                status_code=404,
                detail=(f"в Базе нет персонажей (Entity) и нет project.xlsx по пути {xlsx}"),
            )
        try:
            chars = parse_persons_sheet(xlsx)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(
                status_code=400,
                detail=f"не удалось распарсить лист «Персонажи»: {e}",
            ) from e
        source = "xlsx"
    if not chars:
        raise HTTPException(
            status_code=400,
            detail="нет заполненных персонажей ни в Базе, ни на листе «Персонажи»",
        )
    meta = dict(p.meta or {})
    meta["excel_hero"] = {
        "characters": [c.to_dict() for c in chars],
        "source": source,
    }
    p.meta = meta
    p.updated_at = datetime.utcnow()
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"excel_hero": len(chars), "source": source},
    )
    return {
        "loaded": True,
        "count": len(chars),
        "source": source,
        "characters": [c.to_dict() for c in chars],
    }


@router.delete("/{project_id}/excel-hero", status_code=204)
async def clear_excel_hero(project_id: int, session: AsyncSession = Depends(get_session)) -> None:
    """Убрать excel_hero — hero пойдёт по обычной ветке (hero_descriptions)."""
    p = _project_or_404(await session.get(Project, project_id))
    meta = dict(p.meta or {})
    if "excel_hero" in meta:
        del meta["excel_hero"]
        p.meta = meta
        p.updated_at = datetime.utcnow()
        await commit_with_retry(session)
        await publish_project_event(project_id, event_type="project_updated", payload={"excel_hero": 0})


@router.get("/{project_id}/xlsx")
async def download_xlsx(
    project_id: int,
    node_key: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
) -> FileResponse:
    p = _project_or_404(await session.get(Project, project_id))
    from app.services.node_xlsx_snapshot import resolve_display_xlsx_path

    xlsx, snapshot_name = resolve_display_xlsx_path(p, node_key)
    if not xlsx.exists() and snapshot_name is None:
        sheet = ProjectSheet(file_path=xlsx)
        sheet.ensure_initialized(project_id=p.id, slug=p.slug)
    if not xlsx.exists():
        raise HTTPException(status_code=404, detail="project.xlsx not found")
    if snapshot_name and str(snapshot_name).startswith("upload:"):
        fname = Path(str(snapshot_name).split(":", 1)[-1]).name
    elif snapshot_name:
        fname = Path(str(snapshot_name)).name
    else:
        fname = f"{p.slug}-project.xlsx"
    return FileResponse(
        path=str(xlsx),
        filename=fname,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/{project_id}/xlsx/reload", response_model=ProjectDetail)
async def reload_xlsx(project_id: int, session: AsyncSession = Depends(get_session)) -> Project:
    p = _project_or_404(await session.get(Project, project_id))
    xlsx = p.data_dir / "project.xlsx"
    if not xlsx.exists():
        raise HTTPException(status_code=404, detail="project.xlsx not found")
    await sync_project_xlsx(session, p, xlsx)
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(project_id, event_type="project_updated", payload={"xlsx": "reloaded"})
    return p


@router.post("/{project_id}/xlsx/upload", response_model=ProjectDetail)
async def upload_xlsx(
    project_id: int,
    file: UploadFile = File(...),
    node_key: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
) -> Project:
    p = _project_or_404(await session.get(Project, project_id))
    if node_key:
        from app.web.routers.node_llm import upload_node_llm_table

        await upload_node_llm_table(project_id, node_key, file=file, doc=None, session=session)
        await session.refresh(p)
        return p
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="need .xlsx file")
    dest = p.data_dir / "project.xlsx"
    dest.parent.mkdir(parents=True, exist_ok=True)
    content = await file.read()
    import tempfile

    from app.services.xlsx_versioning import validate_xlsx

    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp.write(content)
        tmp_path = Path(tmp.name)
    validation_err = validate_xlsx(tmp_path)
    if validation_err is not None:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=validation_err)
    tmp_path.replace(dest)
    await sync_project_xlsx(session, p, dest)
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"xlsx": "uploaded", "node_key": node_key},
    )
    return p


def _cell_str(value: object) -> str:
    if value is None:
        return ""
    return str(value)


def _trim_trailing_empty_cols(rows: list[list[str]]) -> list[list[str]]:
    """Drop trailing all-empty columns — do NOT pad to max_cols."""
    if not rows:
        return rows
    width = max((len(r) for r in rows), default=0)
    last = -1
    for c in range(width):
        if any((r[c] if c < len(r) else "").strip() for r in rows):
            last = c
    if last < 0:
        return [[] for _ in rows]
    return [(r + [""] * (last + 1 - len(r)))[: last + 1] for r in rows]


def _trim_trailing_empty_rows(rows: list[list[str]]) -> list[list[str]]:
    end = len(rows)
    while end > 0 and not any(str(c).strip() for c in rows[end - 1]):
        end -= 1
    return rows[:end]


def _col_letter(index0: int) -> str:
    """0 → A, 25 → Z, 26 → AA."""
    n = index0 + 1
    letters: list[str] = []
    while n:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


@router.get("/{project_id}/xlsx/preview")
async def preview_xlsx(
    project_id: int,
    sheet: str | None = Query(None),
    max_rows: int = Query(80, ge=1, le=2000),
    max_cols: int = Query(40, ge=1, le=500),
    start_row: int = Query(1, ge=1, le=5000),
    row: int | None = Query(None, ge=1, le=5000),
    raw: bool = Query(False),
    node_key: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    p = _project_or_404(await session.get(Project, project_id))
    from app.services.node_xlsx_snapshot import resolve_display_xlsx_path

    xlsx, snapshot_name = resolve_display_xlsx_path(p, node_key)
    if not xlsx.exists() and snapshot_name is None:
        sheet_obj = ProjectSheet(file_path=xlsx)
        sheet_obj.ensure_initialized(project_id=p.id, slug=p.slug)
    if not xlsx.exists():
        from app.services.db_virtual_xlsx import build_virtual_project_sheets

        v_sheets = await build_virtual_project_sheets(session, p)
        sheet_names = list(v_sheets.keys())
        active = sheet if sheet in sheet_names else (sheet_names[0] if sheet_names else "план")
        all_v_rows = v_sheets.get(active, [])

        # Выбираем срез строк
        start_idx = max(0, start_row - 1)
        end_idx = min(len(all_v_rows), start_idx + max_rows)
        v_slice = all_v_rows[start_idx:end_idx] if all_v_rows else []

        # Обрезаем ширину до max_cols
        processed_rows = []
        for r in v_slice:
            processed_rows.append(r[:max_cols])

        processed_rows = _trim_trailing_empty_rows(processed_rows)
        processed_rows = _trim_trailing_empty_cols(processed_rows)

        width = max((len(r) for r in processed_rows), default=0)
        col_letters = [_col_letter(i) for i in range(width)]

        return {
            "path": str(xlsx),
            "sheets": sheet_names,
            "active_sheet": active,
            "headers": [],
            "rows": processed_rows,
            "cells": [],
            "start_row": start_row,
            "col_letters": col_letters,
            "truncated_rows": len(all_v_rows) > end_idx,
            "truncated_cols": False,
            "sheet_max_row": len(all_v_rows),
            "sheet_max_col": width,
            "node_key": node_key,
            "xlsx_snapshot": snapshot_name,
        }
    from openpyxl import load_workbook

    wb = load_workbook(xlsx, read_only=True, data_only=True)
    sheets = wb.sheetnames
    active = sheet if (sheet and sheet in sheets) else (sheets[0] if sheets else "")

    if row is not None and active:
        ws = wb[active]
        row_iter = ws.iter_rows(min_row=row, max_row=row, max_col=max_cols, values_only=True)
        row_vals = next(row_iter, None)
        cells = [_cell_str(c) for c in row_vals] if row_vals is not None else []
        while cells and not cells[-1].strip():
            cells.pop()
        wb.close()
        return {
            "path": str(xlsx),
            "sheets": sheets,
            "active_sheet": active,
            "row": row,
            "cells": cells,
            "col_letters": [_col_letter(i) for i in range(len(cells))],
            "node_key": node_key,
            "xlsx_snapshot": snapshot_name,
        }

    headers: list[str] = []
    rows: list[list[str]] = []
    sheet_max_row = 0
    sheet_max_col = 0
    truncated_rows = False
    truncated_cols = False
    if active:
        ws = wb[active]
        # read_only: dimensions may be None — fall back to requested window.
        dim_row = int(ws.max_row or 0)
        dim_col = int(ws.max_column or 0)
        sheet_max_row = dim_row
        sheet_max_col = dim_col
        end_row = start_row + max_rows - 1
        if dim_row > 0:
            end_row = min(end_row, dim_row)
        scan_cols = max_cols
        if dim_col > 0:
            truncated_cols = dim_col > max_cols
            scan_cols = min(max_cols, dim_col)
        else:
            scan_cols = max_cols

        collected = 0
        hit_row_cap = False
        for i, row_vals in enumerate(
            ws.iter_rows(
                min_row=start_row,
                max_row=end_row,
                max_col=scan_cols,
                values_only=True,
            )
        ):
            cells = [_cell_str(c) for c in (row_vals or ())]
            # Keep natural width — never pad up to max_cols (that broke the UI banner).
            if len(cells) > scan_cols:
                cells = cells[:scan_cols]
                truncated_cols = True
            if raw:
                rows.append(cells)
                collected += 1
            elif i == 0:
                headers = cells
                continue
            else:
                rows.append(cells)
                collected += 1
            if collected >= max_rows:
                hit_row_cap = True
                break

        last_loaded = start_row + len(rows) - 1 if rows else start_row - 1
        if hit_row_cap or dim_row > 0 and last_loaded < dim_row:
            truncated_rows = True

        rows = _trim_trailing_empty_rows(rows)
        rows = _trim_trailing_empty_cols(rows)
        if headers:
            headers_trimmed = _trim_trailing_empty_cols([headers])
            headers = headers_trimmed[0] if headers_trimmed else []
            width = max((len(r) for r in rows), default=len(headers))
            headers = headers + [""] * (width - len(headers)) if len(headers) < width else headers[:width]

    wb.close()
    width = max((len(r) for r in rows), default=len(headers))
    col_letters = [_col_letter(i) for i in range(width)]
    return {
        "path": str(xlsx),
        "sheets": sheets,
        "active_sheet": active,
        "headers": headers if not raw else [],
        "rows": rows,
        "start_row": start_row,
        "col_letters": col_letters,
        "truncated_rows": truncated_rows,
        "truncated_cols": truncated_cols,
        "sheet_max_row": sheet_max_row,
        "sheet_max_col": sheet_max_col,
        "node_key": node_key,
        "xlsx_snapshot": snapshot_name,
    }


@router.get("/{project_id}/montage-board")
async def montage_board(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сетка монтажа: озвучка, персонажи, shot1/2 картинки и видео по кадрам."""
    p = _project_or_404(await session.get(Project, project_id))
    from app.services.montage_board import build_montage_board

    try:
        board = await build_montage_board(session, p)
        # get_session не коммитит сам — без commit кэш R15/meta откатывается,
        # и каждый GET снова пишет сотни кадров → database is locked + Failed to fetch.
        await commit_with_retry(session)
        return board
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("GET /montage-board failed project_id={}", project_id)
        raise HTTPException(
            status_code=500,
            detail=f"Не удалось собрать монтаж: {type(e).__name__}: {e}",
        ) from e


@router.get("/{project_id}/montage/variables")
async def montage_variables(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Переменные проекта по нодам графа — данные для панели «Переменные проекта».

    Отдельно от доски: доска тяжёлая и обновляется на каждую правку, а панель
    нужна только по клику «+». Собирает `app/services/montage_variables.py`.
    """
    p = _project_or_404(await session.get(Project, project_id))
    from app.services.montage_variables import build_montage_variables

    try:
        return await build_montage_variables(session, p)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("GET /montage/variables failed project_id={}", project_id)
        raise HTTPException(
            status_code=500,
            detail=f"Не удалось собрать переменные проекта: {type(e).__name__}: {e}",
        ) from e


@router.post("/{project_id}/montage-board/frames/insert")
async def montage_board_insert_frame(
    project_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Вставить кадр между колонками монтажа (дробный sort_key → перенумерация)."""
    from app.services.montage_board_frames import insert_montage_frame

    p = _project_or_404(await session.get(Project, project_id))
    after_raw = body.get("after_frame_id")
    after_id = int(after_raw) if after_raw not in (None, "") else None  # type: ignore[arg-type]
    voiceover = str(body.get("voiceover") or "")
    kind = str(body.get("kind") or "parent")
    try:
        fr = await insert_montage_frame(
            session,
            p,
            after_frame_id=after_id,
            voiceover=voiceover,
            kind=kind,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"montage_frame_inserted": True, "frame_id": fr.id},
    )
    return {
        "ok": True,
        "id": fr.id,
        "uuid": fr.uuid,
        "number": fr.number,
        "sort_key": fr.sort_key,
        "voiceover_text": fr.voiceover_text or "",
    }


@router.post("/{project_id}/montage-board/scenes/merge")
async def montage_board_merge_scenes(
    project_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Склеить две соседние VO-ячейки в одну сцену (без перенумерации)."""
    from app.services.montage_board_frames import merge_montage_scenes

    p = _project_or_404(await session.get(Project, project_id))
    try:
        result = await merge_montage_scenes(
            session,
            p,
            left_frame_id=int(body["left_frame_id"]),
            right_frame_id=int(body["right_frame_id"]),
        )
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="нужны left_frame_id и right_frame_id") from e
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"montage_scenes_merged": True, "parent_id": result.get("parent_id")},
    )
    return result


def _refuse_if_project_busy(p: Project) -> None:
    from app.services.project_state import is_running_status

    if is_running_status(p.status):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Сейчас идёт шаг ({p.status.value}): дождитесь окончания "
                "или остановите его, потом меняйте сцены."
            ),
        )


def _frame_ids_from_body(body: dict) -> list[int] | None:
    raw_ids = (body or {}).get("frame_ids") or (body or {}).get("ids")
    if not raw_ids:
        return None
    try:
        return [int(x) for x in raw_ids]
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="frame_ids — список id") from e


@router.post("/{project_id}/montage-board/scenes/split-undo")
async def montage_board_undo_split(
    project_id: int,
    body: dict = Body(default_factory=dict),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Отменить последнее деление сцены (только если кадры с тех пор не правили)."""
    from app.services.montage_board_frames import undo_montage_split

    p = _project_or_404(await session.get(Project, project_id))
    _refuse_if_project_busy(p)
    try:
        result = await undo_montage_split(session, p, undo_id=(body or {}).get("undo_id"))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"montage_scenes_split_undone": True, "refresh_board": True},
    )
    return result


@router.post("/{project_id}/montage-board/scenes/split")
async def montage_board_split_scenes(
    project_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Разделить VO-ячейку: кадр и правее — новая сцена, или каждый кадр — сцена."""
    from app.services.montage_board_frames import (
        split_montage_scene_at,
        split_montage_scene_frames,
    )

    p = _project_or_404(await session.get(Project, project_id))
    _refuse_if_project_busy(p)
    try:
        frame_id = int(body["frame_id"])
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="нужен frame_id") from e
    explode = bool(body.get("all") or body.get("explode"))
    frame_ids = _frame_ids_from_body(body)
    try:
        if explode:
            result = await split_montage_scene_frames(
                session, p, frame_id=frame_id, frame_ids=frame_ids
            )
        else:
            result = await split_montage_scene_at(
                session, p, at_frame_id=frame_id, frame_ids=frame_ids
            )
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={
            "montage_scenes_split": True,
            "refresh_board": True,
            "frame_id": frame_id,
        },
    )
    return result


@router.patch("/{project_id}/montage-board/frames/{frame_id}/voiceover")
async def montage_board_set_voiceover(
    project_id: int,
    frame_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_board_frames import set_montage_voiceover

    p = _project_or_404(await session.get(Project, project_id))
    try:
        fr = await set_montage_voiceover(
            session, p, frame_id, str(body.get("text") or "")
        )
    except RuntimeError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    await commit_with_retry(session)
    return {
        "ok": True,
        "id": fr.id,
        "number": fr.number,
        "voiceover_text": fr.voiceover_text or "",
    }


@router.delete("/{project_id}/montage-board/frames/{frame_id}")
async def montage_board_delete_frame(
    project_id: int,
    frame_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_board_frames import delete_montage_frame

    p = _project_or_404(await session.get(Project, project_id))
    try:
        result = await delete_montage_frame(session, p, frame_id)
    except RuntimeError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"montage_frame_deleted": True, "frame_id": frame_id},
    )
    return result


async def _scene_editor_state(session: AsyncSession, project: Project, frame_id: int) -> dict:
    from sqlalchemy import select as _select

    from app.services.montage_scene_editor import build_scene_editor_state

    frames = list(
        (
            await session.execute(
                _select(Frame)
                .where(Frame.project_id == project.id)
                .order_by(Frame.sort_key, Frame.number)
            )
        )
        .scalars()
        .all()
    )
    frame = next((fr for fr in frames if int(fr.id) == int(frame_id)), None)
    if frame is None:
        raise HTTPException(status_code=404, detail=f"кадр {frame_id} не найден")
    state = build_scene_editor_state(frames, frame)
    try:
        from app.models import Entity

        ents = list(
            (
                await session.execute(
                    _select(Entity).where(Entity.project_id == project.id)
                )
            )
            .scalars()
            .all()
        )
        names = {
            str(getattr(e, "code", "") or "").strip(): str(getattr(e, "name", "") or "").strip()
            for e in ents
            if str(getattr(e, "type", "") or "") == "character"
            and str(getattr(e, "code", "") or "").strip()
        }
        raw = str((state.get("scene") or {}).get("characters") or "")
        if raw and names:
            tokens = [names.get(tok.strip(), tok.strip()) for tok in raw.split(",")]
            state.setdefault("scene", {})["characters"] = ", ".join(t for t in tokens if t)
    except Exception:
        pass
    return state


@router.get("/{project_id}/montage-board/frames/{frame_id}/scene-editor")
async def montage_board_scene_editor(
    project_id: int,
    frame_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Всё редактируемое у кадра: роль, формат сцены, план, действие, якоря."""
    p = _project_or_404(await session.get(Project, project_id))
    return await _scene_editor_state(session, p, frame_id)


def _spend_stop_http(e: BaseException) -> HTTPException | None:
    """Платный шлюз, потолок трат, касса LLM, нехватка кредитов → 402 с причиной.

    Иначе стоп по деньгам уходил бы в общий 400/502 «GPT не ответил».
    """
    from app.services import spend_guard
    from app.services.credit_ledger import InsufficientCredits
    from app.services.llm_ledger import BudgetExhausted as LedgerBudgetExhausted

    if isinstance(e, InsufficientCredits):
        return HTTPException(status_code=402, detail=f"Недостаточно кредитов: {e}")
    if isinstance(e, spend_guard.PaidCallBlocked):
        return HTTPException(status_code=402, detail=e.message_ru or str(e))
    if isinstance(e, (spend_guard.BudgetExhausted, LedgerBudgetExhausted)) or (
        spend_guard.is_budget_exhausted(e)
    ):
        return HTTPException(
            status_code=402, detail=str(getattr(e, "message_ru", "") or e) or "потолок трат"
        )
    try:
        from app.services.api_tracker_hook import ApiEmergencyBlockedError
    except ImportError:  # pragma: no cover
        return None
    if isinstance(e, ApiEmergencyBlockedError):
        return HTTPException(status_code=423, detail=str(e) or "платные вызовы остановлены")
    return None


@router.post("/{project_id}/montage-board/frames/{frame_id}/scene-action-generate")
async def montage_board_scene_action_generate(
    project_id: int,
    frame_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сгенерировать сцены одной VO-ячейки промтом action (или пересобрать куски N.)."""
    from app.services.montage_action_gpt import generate_cell_scene_action, parse_replace_ns
    from app.services.step_billing import step_billing

    p = _project_or_404(await session.get(Project, project_id))
    passport = body.get("passport") if isinstance(body.get("passport"), dict) else {}
    try:
        # Живой вызов LLM: касса шага, как у вариантов сцены.
        async with step_billing(p, "scene_action"):
            result = await generate_cell_scene_action(
                session,
                p,
                frame_id,
                operator_prompt=str(body.get("prompt") or body.get("operator_prompt") or ""),
                replace_ns=parse_replace_ns(body.get("replace_ns")),
                passport=passport,
            )
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        stop = _spend_stop_http(e)
        if stop is not None:
            raise stop from e
        if isinstance(e, (RuntimeError, ValueError)):
            raise HTTPException(status_code=400, detail=str(e)) from e
        logger.exception(
            "scene-action-generate failed project={} frame={}", project_id, frame_id
        )
        raise HTTPException(
            status_code=502, detail=f"GPT не ответил: {type(e).__name__}: {e}"
        ) from e
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={
            "montage_scene_action_generate": True,
            "refresh_board": True,
            "frame_id": frame_id,
            "replace_ns": result.get("replace_ns") or [],
        },
    )
    return result


@router.post("/{project_id}/montage-board/frames/{frame_id}/scene-generate-with-images")
async def montage_board_scene_generate_with_images(
    project_id: int,
    frame_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """GPT-сцены ячейки. Картинки не генерируются: ответ несёт image_ops для очереди."""
    from app.services.montage_action_gpt import generate_cell_scene_with_images
    from app.services.step_billing import step_billing

    p = _project_or_404(await session.get(Project, project_id))
    passport = body.get("passport") if isinstance(body.get("passport"), dict) else {}
    frame_ids = _frame_ids_from_body(body)
    mode = str(body.get("mode") or "")
    try:
        async with step_billing(p, "scene_improve" if mode == "improve" else "scene_action"):
            result = await generate_cell_scene_with_images(
                session,
                p,
                frame_id,
                operator_prompt=str(body.get("prompt") or body.get("operator_prompt") or ""),
                passport=passport,
                frame_ids=frame_ids,
                mode=mode,
                anchors=body.get("anchors") if isinstance(body.get("anchors"), list) else None,
            )
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        stop = _spend_stop_http(e)
        if stop is not None:
            raise stop from e
        if isinstance(e, (RuntimeError, ValueError)):
            raise HTTPException(status_code=400, detail=str(e)) from e
        logger.exception(
            "scene-generate-with-images failed project={} frame={}", project_id, frame_id
        )
        raise HTTPException(
            status_code=502, detail=f"GPT не ответил: {type(e).__name__}: {e}"
        ) from e

    image_ops = result.get("image_ops") or []
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={
            "montage_scene_action_generate": True,
            "refresh_board": True,
            "frame_id": frame_id,
            "with_images": bool(image_ops),
        },
    )
    return {
        "ok": True,
        **{k: v for k, v in result.items() if k != "report"},
        "report": result.get("report"),
        "image_ops": image_ops,
        "started": False,
        "already_running": False,
        "images": len(image_ops),
        "message": (
            "сцены записаны · очередь: сцена → кадры"
            if image_ops
            else "сцены записаны"
        ),
    }


@router.post("/{project_id}/montage-board/frames/{frame_id}/scene-improve")
async def montage_board_scene_improve(
    project_id: int,
    frame_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """fw_action → fw_shots → fw_qc на одну ячейку, затем очередь картинок: сцена → кадры."""
    payload = dict(body or {})
    payload["mode"] = "improve"
    return await montage_board_scene_generate_with_images(
        project_id, frame_id, payload, session
    )


@router.post("/{project_id}/montage-board/frames/{frame_id}/scene-variants")
async def montage_board_scene_variants(
    project_id: int,
    frame_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Подобрать варианты действия / формата сцены / якорей знанием нод сцен."""
    from app.services.montage_scene_editor import VARIANT_KINDS, generate_scene_variants
    from app.services.step_billing import step_billing

    p = _project_or_404(await session.get(Project, project_id))
    kind = str(body.get("kind") or "action").strip()
    if kind not in VARIANT_KINDS:
        raise HTTPException(status_code=400, detail=f"неизвестный вид вариантов: {kind}")
    state = await _scene_editor_state(session, p, frame_id)
    try:
        # Варианты — живой вызов LLM: тарифицируется кассой (смета по факту,
        # точная цена — после данных владельца, TODO(reprice)).
        async with step_billing(p, "scene_variant"):
            return await generate_scene_variants(
                state,
                kind=kind,
                desc=str(body.get("desc") or ""),
                count=int(body.get("count") or 3),
                project_id=project_id,
            )
    except Exception as e:  # noqa: BLE001
        logger.exception(
            "scene-variants failed project={} frame={} kind={}", project_id, frame_id, kind
        )
        raise HTTPException(
            status_code=502, detail=f"GPT не ответил: {type(e).__name__}: {e}"
        ) from e


@router.post("/{project_id}/montage-board/coverage")
async def montage_board_apply_coverage(
    project_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Записать роль / план сразу в БД — без очереди «Применить правки»."""
    from app.services.montage_board import build_montage_board
    from app.services.montage_board_meta import normalize_queue_ops
    from app.services.montage_coverage_ops import COVERAGE_OP_TYPES, apply_coverage_op

    p = _project_or_404(await session.get(Project, project_id))
    cleaned = normalize_queue_ops([body])
    if len(cleaned) != 1:
        raise HTTPException(status_code=400, detail="нужна одна coverage-операция")
    op = cleaned[0]
    if str(op.get("type") or "") not in COVERAGE_OP_TYPES:
        raise HTTPException(status_code=400, detail="это не coverage-операция")
    try:
        result = await apply_coverage_op(session, p, op)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"montage_coverage": True, "type": op.get("type")},
    )
    board = await build_montage_board(session, p)
    frame_number = int(op["frame_number"])
    row = next(
        (fr for fr in (board.get("frames") or []) if int(fr.get("number") or 0) == frame_number),
        None,
    )
    return {
        "ok": True,
        "highlight": result.get("highlight"),
        "shot_kind": (row or {}).get("shot_kind"),
        "shot_parent_number": (row or {}).get("shot_parent_number"),
        "ref_parent": (row or {}).get("ref_parent"),
        "frame": row,
    }


@router.post("/{project_id}/montage-board/queue")
async def montage_board_save_queue(
    project_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сохранить очередь pending_ops на сервер (без запуска apply).

    Иначе очередь живёт только в React state и слетает при refresh/рестарте.
    """
    from app.services.montage_board_apply_job import get_apply_job
    from app.services.montage_board_meta import (
        montage_meta,
        normalize_queue_ops,
        public_board_meta,
        set_montage_meta,
        should_accept_queue_save,
    )

    p = _project_or_404(await session.get(Project, project_id))
    cleaned = normalize_queue_ops(body.get("pending_ops"))

    board = montage_meta(p)
    existing = list(board.get("pending_ops") or [])
    job = get_apply_job(p)
    accept, rejected = should_accept_queue_save(
        cleaned=cleaned,
        existing=existing,
        apply_running=job.get("status") == "running",
        force_clear=bool(body.get("force_clear")),
    )
    if not accept:
        return {
            "ok": False,
            "rejected": rejected,
            "pending_ops": existing,
            "meta": public_board_meta(board),
            "message": (
                "Apply ещё идёт — очередь не перезаписываем более коротким списком"
                if rejected == "apply_running"
                else "Пустая очередь не затирает существующую (нужен force_clear)"
            ),
        }

    board["pending_ops"] = cleaned
    if isinstance(body.get("video_trims"), dict):
        board["video_trims"] = body["video_trims"]
    set_montage_meta(p, board)
    await commit_with_retry(session)
    return {"ok": True, "pending_ops": cleaned, "meta": public_board_meta(board)}


@router.post("/{project_id}/montage-board/apply")
async def montage_board_apply(
    project_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сохранить trim и выполнить очередь regen (без remount)."""
    from app.services.montage_board import build_montage_board
    from app.services.montage_board_apply import apply_montage_board
    from app.services.montage_board_apply_job import get_apply_job, spawn_apply_job

    p = _project_or_404(await session.get(Project, project_id))
    ops = list(body.get("pending_ops") or [])
    trims = body.get("video_trims")

    if ops:
        from app.services.step_cancel import clear_stop

        clear_stop(project_id)
        job = get_apply_job(p)
        if job.get("status") == "running":
            board = await build_montage_board(session, p)
            return {
                "started": False,
                "already_running": True,
                "ok": False,
                "job": job,
                "meta": board["meta"],
            }
        # Сразу пишем running в meta — иначе первый poll UI видит старый
        # done/error и мгновенно показывает «Генерация завершена».
        from datetime import datetime

        from app.services.montage_board_meta import montage_meta, set_montage_meta

        board = montage_meta(p)
        board["apply_job"] = {
            "status": "running",
            "error": None,
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "total_ops": len(ops),
            "done_ops": 0,
        }
        set_montage_meta(p, board)
        await commit_with_retry(session)
        spawn_apply_job(project_id, video_trims=trims, pending_ops=ops)
        return {
            "started": True,
            "ok": True,
            "job": {"status": "running", "total_ops": len(ops)},
            "message": f"Генерация {len(ops)} операций запущена в фоне",
        }

    result = await apply_montage_board(
        session,
        p,
        video_trims=trims,
        pending_ops=ops,
    )
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={
            "montage_board_apply": True,
            "status": "done" if result.get("ok") else "error",
            "ok": result.get("ok"),
            "errors": result.get("errors"),
        },
    )
    return result


@router.get("/{project_id}/montage-board/apply-status")
async def montage_board_apply_status(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_board_apply_job import get_apply_job

    p = _project_or_404(await session.get(Project, project_id))
    return {"job": get_apply_job(p)}


@router.post("/{project_id}/montage-board/montage")
async def montage_board_montage(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Кнопка «Монтаж» — remount-video в фоне (озвучка + FFmpeg)."""

    from app.services.montage_board_montage_job import get_montage_job, spawn_montage_job

    p = _project_or_404(await session.get(Project, project_id))
    from app.services.project_control import clear_user_stop_gate
    from app.services.step_cancel import clear_stop

    clear_user_stop_gate(p)
    clear_stop(project_id)
    await session.flush()
    job = get_montage_job(p)
    if job.get("status") == "running":
        return {"started": False, "already_running": True, "job": job}
    spawn_montage_job(project_id)
    return {"started": True, "job": {"status": "running"}}


@router.get("/{project_id}/montage-board/montage-status")
async def montage_board_montage_status(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_board_montage_job import get_montage_job

    p = _project_or_404(await session.get(Project, project_id))
    return {"job": get_montage_job(p)}


@router.post("/{project_id}/montage-board/recover-outsee")
async def montage_board_recover_outsee(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Запускает фоновый скан Outsee → сохранение/замена кадров (кнопка не зависает)."""
    p = _project_or_404(await session.get(Project, project_id))
    from app.services.montage_board_meta import montage_meta, public_board_meta
    from app.services.montage_outsee_recover_job import (
        get_recover_job,
        spawn_recover_job,
    )
    from app.services.outsee_lane import outsee_lane_busy
    from app.services.step_cancel import clear_stop

    job = get_recover_job(p)
    if job.get("status") == "running":
        return {
            "started": False,
            "already_running": True,
            "ok": False,
            "job": job,
            "meta": public_board_meta(montage_meta(p)),
            "message": "Уже забираем правки из Outsee",
        }
    if outsee_lane_busy():
        raise HTTPException(
            status_code=409,
            detail=("Outsee занят Generate/apply — дождитесь окончания и нажмите снова"),
        )
    clear_stop(project_id)
    spawn_recover_job(project_id)
    return {
        "started": True,
        "ok": True,
        "job": {"status": "running"},
        "message": "Забираем правки из Outsee в фоне",
        "meta": public_board_meta(montage_meta(p)),
    }


@router.get("/{project_id}/montage-board/recover-outsee-status")
async def montage_board_recover_outsee_status(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_outsee_recover_job import get_recover_job

    p = _project_or_404(await session.get(Project, project_id))
    return {"job": get_recover_job(p)}


@router.post("/{project_id}/montage-board/swap-shots")
async def montage_board_swap_shots(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    kind: str = Query("both", pattern="^(image|video|both)$"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Поменять местами shot1 ↔ shot2 (картинки и/или видео + промты)."""
    from app.services.montage_board_assets import swap_shot_media

    p = _project_or_404(await session.get(Project, project_id))
    result = await swap_shot_media(
        session,
        p,
        frame_number,
        kind=kind,  # type: ignore[arg-type]
    )
    await commit_with_retry(session)
    if not result.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=result.get("reason") or "нечего менять",
        )
    return result


@router.post("/{project_id}/montage-board/swap-slots")
async def montage_board_swap_slots(
    project_id: int,
    kind: str = Query(..., pattern="^(image|video)$"),
    a_frame: int = Query(..., ge=1),
    a_shot: int = Query(..., ge=1, le=2),
    b_frame: int = Query(..., ge=1),
    b_shot: int = Query(..., ge=1, le=2),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Обмен двух слотов одного типа между любыми кадрами (кнопка↔кнопка в UI)."""
    from app.services.montage_board_assets import swap_media_slots

    p = _project_or_404(await session.get(Project, project_id))
    result = await swap_media_slots(
        session,
        p,
        kind=kind,  # type: ignore[arg-type]
        a_frame=a_frame,
        a_shot=a_shot,
        b_frame=b_frame,
        b_shot=b_shot,
    )
    await commit_with_retry(session)
    if not result.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=result.get("reason") or "не удалось поменять местами",
        )
    return result


@router.post("/{project_id}/montage-board/move-image")
async def montage_board_move_image(
    project_id: int,
    from_frame: int = Query(..., ge=1),
    from_shot: int = Query(..., ge=1, le=2),
    to_frame: int = Query(..., ge=1),
    to_shot: int = Query(..., ge=1, le=2),
    from_slot: str = Query(""),
    to_slot: str = Query(""),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Перенести картинку в другой слот (в т.ч. пустой); если цель занята — swap."""
    from app.services.montage_board_assets import move_scene_image

    p = _project_or_404(await session.get(Project, project_id))
    result = await move_scene_image(
        session,
        p,
        from_frame=from_frame,
        from_shot=from_shot,
        to_frame=to_frame,
        to_shot=to_shot,
        from_slot=from_slot,
        to_slot=to_slot,
    )
    await commit_with_retry(session)
    if not result.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=result.get("reason") or "не удалось перенести",
        )
    return result


@router.post("/{project_id}/montage-board/delete-image")
async def montage_board_delete_image(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    shot: int = Query(1, ge=1, le=2),
    slot: str = Query(""),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_board_assets import delete_scene_image
    from app.services.montage_board_meta import mark_stale_videos, montage_meta, set_montage_meta

    p = _project_or_404(await session.get(Project, project_id))
    deleted = await delete_scene_image(session, p, frame_number, shot=shot, slot=slot)
    board = montage_meta(p)
    mark_stale_videos(board, frame_number, shot=shot)
    set_montage_meta(p, board)
    await commit_with_retry(session)
    return {"ok": deleted, "frame_number": frame_number, "shot": shot}


@router.post("/{project_id}/montage-board/delete-video")
async def montage_board_delete_video(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    shot: int = Query(1, ge=1, le=2),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_board_assets import delete_scene_video

    p = _project_or_404(await session.get(Project, project_id))
    deleted = await delete_scene_video(session, p, frame_number, shot=shot)
    await commit_with_retry(session)
    return {"ok": deleted, "frame_number": frame_number, "shot": shot}


async def _board_frame_or_404(
    session: AsyncSession, project: Project, frame_number: int
) -> Frame:
    from sqlalchemy import select as _select

    frame = (
        await session.execute(
            _select(Frame).where(
                Frame.project_id == project.id, Frame.number == frame_number
            )
        )
    ).scalar_one_or_none()
    if frame is None:
        raise HTTPException(status_code=404, detail=f"кадр {frame_number} не найден")
    return frame


# --- Операции по отдельному шоту плана (S1-K1) с доски монтажа -------------
# Доска в режиме шотов рисует колонку на каждый кадр из attrs["кадры"]. У этих
# шотов нет слотов shot1/shot2, поэтому старые операции (regen/upload/delete by
# frame+shot) к ним не применимы: тут свои точечные ручки.

_SHOT_ID_RE = re.compile(r"^s(\d+)-k(\d+)$", re.IGNORECASE)


def _shot_id_or_400(shot_id: str) -> str:
    text = str(shot_id or "").strip()
    matched = _SHOT_ID_RE.match(text)
    if not matched:
        raise HTTPException(status_code=400, detail=f"неверный id шота: {shot_id!r}")
    return f"S{int(matched.group(1))}-K{int(matched.group(2))}"


def _shot_cards_of(frame: Frame) -> list[dict]:
    attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
    return [dict(c) for c in (attrs.get("кадры") or []) if isinstance(c, dict)]


def _shot_card_of(cards: list[dict], shot_id: str) -> dict:
    card = next((c for c in cards if str(c.get("id") or "") == shot_id), None)
    if card is None:
        raise HTTPException(status_code=404, detail=f"шот {shot_id} не найден в кадре")
    return card


def _shot_phase_or_400(shot_id: str) -> tuple[str, bool]:
    text = str(shot_id or "").strip()
    is_end = text.upper().endswith("-END")
    return _shot_id_or_400(text[:-4] if is_end else text), is_end


def _set_shot_prompt(card: dict, text: str, *, end: bool) -> str:
    """Записать текст промта в каноническое поле карточки шота.

    Для V2-карточки меняется prompt выбранной фазы (start/end) и
    required_text этой фазы. Остальные данные и метаданные контракта
    сохраняются.
    """
    phase = "end" if end else "start"
    contract = card.get("image_prompt")
    legacy_key = "промт_картинки_конец" if end else "промт_картинки"
    if isinstance(contract, dict):
        state = contract.get(phase)
        if not isinstance(state, dict):
            raise ValueError(f"у шота нет {phase}-промта")
        from app.services.plan_cinema.prompt_blocks import normalize_prompt_text

        state["prompt"] = normalize_prompt_text(text, state, card)
        # Сохранённая правка становится опубликованным текстом: старые
        # required_text уже не соответствуют ему и блокируют регенерацию.
        state["required_text"] = [
            line for line in state["prompt"].splitlines() if line.strip()
        ]
        # Держим legacy-поле в том же состоянии, чтобы окна/старые ветки не
        # показывали прежний текст после правки v2-промта.
        card[legacy_key] = state["prompt"]
        return f"image_prompt.{phase}"
    card[legacy_key] = text
    return legacy_key


@router.post("/{project_id}/montage-board/shot-prompt")
async def montage_board_shot_prompt(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    shot_id: str = Query(...),
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сохранить промт одного шота: image_prompt.start/end или legacy-поле."""
    from app.services.plan_cinema.apply import write_scene_attrs

    p = _project_or_404(await session.get(Project, project_id))
    card_id, is_end = _shot_phase_or_400(shot_id)
    frame = await _board_frame_or_404(session, p, frame_number)
    cards = _shot_cards_of(frame)
    card = _shot_card_of(cards, card_id)
    text = str(body.get("prompt") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="пустой промт картинки")
    try:
        target = _set_shot_prompt(card, text, end=is_end)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await write_scene_attrs(session, p, str(frame.uuid), {"кадры": cards})
    await commit_with_retry(session)
    return {"ok": True, "shot_id": card_id, "phase": target, "chars": len(text)}


@router.post("/{project_id}/montage-board/shot-image-regen")
async def montage_board_shot_image_regen(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    shot_id: str = Query(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Перерисовать картинку одного шота по его ``промт_картинки``."""
    from app.services.plan_cinema import shots_render

    p = _project_or_404(await session.get(Project, project_id))
    try:
        target_id, path = await shots_render.regenerate_shot_image(
            session, p, frame_number=frame_number, shot_id=shot_id
        )
    except shots_render.ShotReferenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except shots_render.ShotTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    await commit_with_retry(session)
    return {
        "ok": True,
        "shot_id": target_id,
        "path": str(path),
        "preview_url": f"/api/files?path={path}",
    }


@router.post("/{project_id}/montage-board/shot-image-upload")
async def montage_board_shot_image_upload(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    shot_id: str = Query(...),
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Залить свою картинку на шот: ``shots/<Sx-Ky>.png``."""
    import os as _os

    from app.services.plan_cinema import shots_render
    from app.services.plan_cinema.shots_render import shot_path
    from app.web.routers.projects import _shot_card_prompt

    p = _project_or_404(await session.get(Project, project_id))
    card_id, is_end = _shot_phase_or_400(shot_id)
    target_id = f"{card_id}-END" if is_end else card_id
    frame = await _board_frame_or_404(session, p, frame_number)
    card = _shot_card_of(_shot_cards_of(frame), card_id)
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="пустой файл")
    path = shot_path(p, target_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(content)
    _os.replace(tmp, path)
    await shots_render._record(
        session,
        p,
        shot_id=target_id,
        frame_number=frame_number,
        path=path,
        prompt=_shot_card_prompt(card, end=is_end),
        refs=[],
    )
    await commit_with_retry(session)
    return {
        "ok": True,
        "shot_id": target_id,
        "path": str(path),
        "preview_url": f"/api/files?path={path}",
    }


@router.post("/{project_id}/montage-board/shot-image-delete")
async def montage_board_shot_image_delete(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    shot_id: str = Query(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Удалить картинку шота (файл и его json-описание)."""
    from app.services.plan_cinema.shots_render import shot_path

    p = _project_or_404(await session.get(Project, project_id))
    card_id, is_end = _shot_phase_or_400(shot_id)
    target_id = f"{card_id}-END" if is_end else card_id
    frame = await _board_frame_or_404(session, p, frame_number)
    _shot_card_of(_shot_cards_of(frame), card_id)
    path = shot_path(p, target_id)
    deleted = False
    for target in (path, path.with_name(path.name + ".json")):
        if target.is_file():
            target.unlink()
            deleted = True
    rows = (
        (
            await session.execute(
                select(Artifact).where(
                    Artifact.project_id == p.id,
                    Artifact.kind == ArtifactKind.scene_image,
                )
            )
        )
        .scalars()
        .all()
    )
    for art in rows:
        if str((art.meta or {}).get("shot_id") or "").strip() == target_id:
            await session.delete(art)
            deleted = True
    await commit_with_retry(session)
    return {"ok": deleted, "shot_id": target_id}


@router.get("/{project_id}/montage-board/ref-assets")
async def montage_board_ref_assets(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Готовые рефы проекта: персонажи и предметы, которые можно приложить."""
    from app.services.montage_board import _entity_name_maps
    from app.services.montage_frame_refs import list_ref_assets

    p = _project_or_404(await session.get(Project, project_id))
    char_names, item_names = await _entity_name_maps(session, project_id)
    assets = list_ref_assets(
        p.data_dir, names={"character": char_names, "item": item_names}
    )
    return {"assets": assets}


@router.post("/{project_id}/montage-board/refs")
async def montage_board_add_ref(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    kind: str = Query("other"),
    name: str = Query(""),
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Загрузить новый референс кадру: файл + вид + имя."""
    from app.services.montage_frame_refs import add_manual_ref, manual_refs_for_board

    p = _project_or_404(await session.get(Project, project_id))
    frame = await _board_frame_or_404(session, p, frame_number)
    content = await file.read()
    suffix = Path(file.filename or "ref.png").suffix or ".png"
    try:
        add_manual_ref(
            frame,
            data_dir=p.data_dir,
            kind=kind,
            name=name,
            content=content,
            suffix=suffix,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await commit_with_retry(session)
    return {
        "ok": True,
        "frame_number": frame_number,
        "refs": manual_refs_for_board(p.data_dir, frame),
    }


@router.post("/{project_id}/montage-board/link-ref")
async def montage_board_link_ref(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    file: str = Query(...),
    kind: str = Query(""),
    name: str = Query(""),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Приложить кадру готовый реф проекта — без загрузки файла."""
    from app.services.montage_frame_refs import link_ref_asset, manual_refs_for_board

    p = _project_or_404(await session.get(Project, project_id))
    frame = await _board_frame_or_404(session, p, frame_number)
    try:
        link_ref_asset(frame, data_dir=p.data_dir, file=file, kind=kind, name=name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await commit_with_retry(session)
    return {
        "ok": True,
        "frame_number": frame_number,
        "refs": manual_refs_for_board(p.data_dir, frame),
    }


@router.post("/{project_id}/montage-board/delete-ref")
async def montage_board_delete_ref(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    ref_id: str = Query(...),
    kind: str = Query("manual"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy import select as _select

    from app.models import Frame
    from app.services.montage_frame_refs import (
        delete_manual_ref,
        manual_refs_for_board,
        unlink_scene_ref,
    )

    p = _project_or_404(await session.get(Project, project_id))
    frame = await _board_frame_or_404(session, p, frame_number)
    kind_n = (kind or "manual").strip().lower()
    if kind_n in {"character", "item", "персонаж", "предмет"}:
        frames = list(
            (
                await session.execute(_select(Frame).where(Frame.project_id == p.id))
            ).scalars().all()
        )
        deleted = unlink_scene_ref(frame, frames, kind=kind_n, ref_id=ref_id)
    else:
        deleted = delete_manual_ref(frame, data_dir=p.data_dir, ref_id=ref_id)
    await commit_with_retry(session)
    return {
        "ok": deleted,
        "frame_number": frame_number,
        "refs": manual_refs_for_board(p.data_dir, frame),
    }


@router.post("/{project_id}/montage-board/select-ref")
async def montage_board_select_ref(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    code: str = Query(...),
    selected: bool = Query(True),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Выбрать/снять реф кадра чекбоксом в окне референсов.

    В отличие от ``delete-ref`` ничего не удаляет: только ставит/снимает
    ``ref_hidden`` на VO-ячейке, поэтому выбор обратим.
    """
    from sqlalchemy import select as _select

    from app.models import Frame
    from app.services.montage_frame_refs import set_ref_hidden

    p = _project_or_404(await session.get(Project, project_id))
    frame = await _board_frame_or_404(session, p, frame_number)
    frames = list(
        (
            await session.execute(_select(Frame).where(Frame.project_id == p.id))
        ).scalars().all()
    )
    hidden = set_ref_hidden(frame, frames, code=code, hidden=not selected)
    await commit_with_retry(session)
    return {
        "ok": True,
        "frame_number": frame_number,
        "code": code,
        "selected": selected,
        "hidden_refs": hidden,
    }


@router.post("/{project_id}/montage-board/upload-image")
async def montage_board_upload_image(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    shot: int = Query(1, ge=1, le=2),
    slot: str = Query(""),
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_board_assets import save_scene_image_upload
    from app.services.montage_board_meta import mark_stale_videos, montage_meta, set_montage_meta

    p = _project_or_404(await session.get(Project, project_id))
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="пустой файл")
    suffix = Path(file.filename or "upload.png").suffix or ".png"
    path = await save_scene_image_upload(
        session, p, frame_number, shot=shot, content=content, suffix=suffix, slot=slot
    )
    board = montage_meta(p)
    mark_stale_videos(board, frame_number, shot=shot)
    set_montage_meta(p, board)
    await commit_with_retry(session)
    return {
        "ok": True,
        "path": str(path),
        "preview_url": f"/api/files?path={path}",
        "frame_number": frame_number,
        "shot": shot,
    }


@router.post("/{project_id}/montage-board/upload-video")
async def montage_board_upload_video(
    project_id: int,
    frame_number: int = Query(..., ge=1),
    shot: int = Query(1, ge=1, le=2),
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.montage_board_assets import save_scene_video_upload
    from app.services.montage_board_meta import clear_stale_video, montage_meta, set_montage_meta

    p = _project_or_404(await session.get(Project, project_id))
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="пустой файл")
    suffix = Path(file.filename or "upload.mp4").suffix or ".mp4"
    path = await save_scene_video_upload(session, p, frame_number, shot=shot, content=content, suffix=suffix)
    board = montage_meta(p)
    clear_stale_video(board, frame_number, shot)
    set_montage_meta(p, board)
    await commit_with_retry(session)
    return {
        "ok": True,
        "path": str(path),
        "preview_url": f"/api/files?path={path}",
        "frame_number": frame_number,
        "shot": shot,
    }


@router.post("/{project_id}/montage-board/upload-voice")
async def montage_board_upload_voice(
    project_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сохраняет озвучку как ``audio/voice_full.<ext>`` — так её видит монтаж/assemble."""
    from sqlalchemy.orm.attributes import flag_modified

    p = _project_or_404(await session.get(Project, project_id))
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="пустой файл")
    audio_dir = p.data_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or "voice.mp3").suffix.lower() or ".mp3"
    if suffix not in {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}:
        suffix = ".mp3"
    # Каноническое имя, которое find_voice_full_on_disk / remount подхватывают.
    dest = audio_dir / f"voice_full{suffix}"
    dest.write_bytes(content)
    meta = dict(p.meta or {})
    meta["montage_voice_path"] = str(dest)
    p.meta = meta
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return {"ok": True, "path": str(dest), "filename": dest.name}


@router.post("/{project_id}/montage-board/upload-music")
async def montage_board_upload_music(
    project_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сохраняет BGM как ``music/bgm.<ext>`` — канон для resolve_bgm."""
    from sqlalchemy.orm.attributes import flag_modified

    p = _project_or_404(await session.get(Project, project_id))
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="пустой файл")
    music_dir = p.data_dir / "music"
    music_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or "bgm.mp3").suffix.lower() or ".mp3"
    if suffix not in {".mp3", ".wav", ".m4a", ".ogg", ".flac"}:
        suffix = ".mp3"
    dest = music_dir / f"bgm{suffix}"
    dest.write_bytes(content)
    meta = dict(p.meta or {})
    meta["bgm_path"] = str(dest)
    p.meta = meta
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return {"ok": True, "path": str(dest), "filename": dest.name}


@router.get("/{project_id}/assets")
async def list_project_assets(
    project_id: int,
    kind: str = Query("all", pattern="^(all|hero|items|locations|backgrounds|images|videos|audio|final|text)$"),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    p = _project_or_404(await session.get(Project, project_id))
    out: list[dict] = []
    archived_chars: set[str] = set()
    if kind in ("all", "hero"):
        from app.services.db_v2 import archived_character_codes

        archived_chars = await archived_character_codes(session, project_id)

    # DB artifacts
    if kind in ("all", "hero", "items", "locations", "backgrounds", "images", "videos", "audio", "final"):
        from sqlalchemy import select

        arts = (
            (
                await session.execute(
                    select(Artifact)
                    .where(Artifact.project_id == project_id)
                    .order_by(Artifact.created_at.desc(), Artifact.id.desc())
                )
            ).scalars().all()
        )
        kind_map = {
            "hero": {ArtifactKind.hero_reference},
            "items": {ArtifactKind.item_reference},
            "locations": {ArtifactKind.location_reference},
            "backgrounds": {ArtifactKind.background_reference},
            "images": {ArtifactKind.scene_image},
            "videos": {ArtifactKind.scene_video},
            "audio": {ArtifactKind.audio, ArtifactKind.subtitle},
            "final": {ArtifactKind.final_video},
        }
        for a in arts:
            if kind != "all" and a.kind not in kind_map.get(kind, set()):
                continue
            if a.kind == ArtifactKind.location_reference and (a.meta or {}).get("archived") is True:
                continue
            if a.kind == ArtifactKind.hero_reference:
                hcode = str(
                    (a.meta or {}).get("excel_id") or Path(a.path or "").stem
                ).strip().lower()
                if hcode in archived_chars:
                    continue
            rel = _rel_path(a.path) if a.path else None
            out.append(
                {
                    "source": "artifact",
                    "id": a.uuid,
                    "kind": a.kind.value if hasattr(a.kind, "value") else str(a.kind),
                    "path": a.path,
                    "preview_url": (
                        f"/api/artifacts/{a.uuid}/file{_file_version(a.path, sep='?')}"
                        if a.uuid
                        else None
                    ),
                    "frame_id": a.frame_id,
                    "meta": a.meta or {},
                }
            )

    # Disk scan (fallback)
    base = p.data_dir
    subdirs = {
        "hero": ["characters", "hero"],
        "items": ["items", "objects"],
        "images": ["scenes", "images"],
        "videos": ["videos", "clips"],
        "audio": ["audio", "subs", "music", "sfx"],
        "final": ["final"],
        "text": [],
    }
    if kind in ("all", "text"):
        for name in ("voiceover.txt", "script.txt", "general_plan.txt"):
            fp = base / name
            if fp.exists():
                out.append(
                    {
                        "source": "file",
                        "id": name,
                        "kind": "text",
                        "path": str(fp),
                        "preview_url": f"/api/files?path={fp}",
                        "label": name,
                    }
                )
        plan = base / "project.xlsx"
        if plan.exists():
            out.append(
                {
                    "source": "file",
                    "id": "project.xlsx",
                    "kind": "xlsx",
                    "path": str(plan),
                    "preview_url": None,
                    "label": "Таблица проекта",
                }
            )

    scan_kind = kind if kind in subdirs else None
    if scan_kind or kind == "all":
        keys = [scan_kind] if scan_kind else list(subdirs.keys())
        for k in keys:
            for sub in subdirs.get(k, []):
                d = base / sub
                if not d.is_dir():
                    continue
                for fp in sorted(d.rglob("*")):
                    if not fp.is_file():
                        continue
                    if fp.suffix.lower() not in {
                        ".png",
                        ".jpg",
                        ".jpeg",
                        ".webp",
                        ".mp4",
                        ".webm",
                        ".wav",
                        ".mp3",
                    }:
                        continue
                    if k == "hero" and fp.stem.strip().lower() in archived_chars:
                        continue
                    rel = _rel_path(str(fp))
                    out.append(
                        {
                            "source": "file",
                            "id": rel,
                            "kind": k,
                            "path": str(fp),
                            "preview_url": f"/api/files?path={fp}",
                            "label": fp.name,
                        }
                    )
    return out


def _upload_to_png(content: bytes) -> tuple[bytes, tuple[int, int]]:
    """Проверить загрузку и вернуть PNG-байты + размер. PNG не пережимаем."""
    from PIL import Image

    with Image.open(io.BytesIO(content)) as image:
        image.load()
        size = (int(image.size[0]), int(image.size[1]))
        if (image.format or "").upper() == "PNG":
            return content, size
        if image.mode not in {"1", "L", "LA", "P", "RGB", "RGBA"}:
            image = image.convert("RGBA" if "A" in image.mode else "RGB")
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue(), size


def _atomic_write_bytes(target: Path, content: bytes) -> None:
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        tmp.write_bytes(content)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


async def _unit_artifact_rows(
    session: AsyncSession, project_id: int, scope: str, code: str
) -> list[Artifact]:
    from app.services.image_history import KINDS, artifact_code

    kind = getattr(ArtifactKind, KINDS[scope])
    rows = (
        await session.execute(
            select(Artifact)
            .where(Artifact.project_id == project_id, Artifact.kind == kind)
            .order_by(Artifact.id.desc())
        )
    ).scalars().all()
    return [a for a in rows if artifact_code(scope, a.meta, a.path) == code]


async def _upload_item_image(
    session: AsyncSession,
    p: Project,
    *,
    content: bytes,
    filename: str,
    content_type: str | None,
    item_index: int,
    request_id: str,
) -> dict:
    from app.services.image_history import archive_artifact, sha256_file, upload_metadata

    code = f"predmet{int(item_index)}"
    target = Path(p.data_dir) / "items" / f"{code}_{uuid.uuid4().hex[:8]}.png"
    rows = await _unit_artifact_rows(session, p.id, "items", code)
    latest = rows[0] if rows else None
    png, _size = _upload_to_png(content)
    _atomic_write_bytes(target, png)
    upload = upload_metadata(
        filename,
        content_type=content_type,
        original_bytes=content,
        stored_sha=sha256_file(target),
        request_id=request_id,
    )
    latest_meta = dict(latest.meta or {}) if latest else {}
    description = str(latest_meta.get("description") or "")
    descriptions = list(p.item_descriptions or [])
    if 0 < int(item_index) <= len(descriptions):
        description = str(descriptions[int(item_index) - 1] or description)
    meta = dict(latest_meta)
    meta.update(
        {
            **upload,
            "item_index": int(item_index),
            "item_id": code,
            "description": description,
            "source": "upload",
        }
    )
    artifact = Artifact(
        project_id=p.id,
        frame_id=None,
        kind=ArtifactKind.item_reference,
        uuid=uuid.uuid4().hex,
        path=str(target),
        meta=meta,
    )
    session.add(artifact)
    await session.flush()
    try:
        from app.orchestrator.steps.generate_items import _publish_item_aliases

        await _publish_item_aliases(session, p)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[#{}] item upload: алиасы не обновлены ({})", p.id, exc)
    archive_artifact(p, "items", f"item:{code}", artifact, archived_reason="uploaded")
    return {
        "scope": "items",
        "unit_key": f"item:{code}",
        "artifact": artifact,
        "target": target,
        "upload": upload,
    }


async def _upload_hero_image(
    session: AsyncSession,
    p: Project,
    *,
    content: bytes,
    filename: str,
    content_type: str | None,
    code: str,
    request_id: str,
) -> dict:
    from app.services.image_history import archive_artifact, archive_file, sha256_file, upload_metadata

    safe_code = "".join(ch for ch in code if ch.isalnum() or ch in "_-")[:24] or "hero"
    unit_key = f"hero:{safe_code}"
    target = Path(p.data_dir) / "characters" / f"{safe_code}.png"
    rows = await _unit_artifact_rows(session, p.id, "heroes", safe_code)
    latest = rows[0] if rows else None
    if target.is_file():
        same = (
            latest
            if latest
            and latest.path
            and Path(latest.path).resolve() == target.resolve()
            else None
        )
        archive_file(
            p,
            "heroes",
            unit_key,
            target,
            artifact_meta=(same.meta if same else None),
            artifact_id=(same.id if same else None),
            archived_reason="before_upload",
        )
    png, _size = _upload_to_png(content)
    _atomic_write_bytes(target, png)
    upload = upload_metadata(
        filename,
        content_type=content_type,
        original_bytes=content,
        stored_sha=sha256_file(target),
        request_id=request_id,
    )
    meta = dict(latest.meta or {}) if latest else {}
    meta.setdefault("code", safe_code)
    meta.update({"source": "upload", **upload})
    artifact = Artifact(
        project_id=p.id,
        frame_id=None,
        kind=ArtifactKind.hero_reference,
        uuid=uuid.uuid4().hex,
        path=str(target),
        meta=meta,
    )
    session.add(artifact)
    await session.flush()
    archive_artifact(p, "heroes", unit_key, artifact, archived_reason="uploaded")
    return {
        "scope": "heroes",
        "unit_key": unit_key,
        "artifact": artifact,
        "target": target,
        "upload": upload,
    }


async def _upload_existing_image(
    session: AsyncSession,
    p: Project,
    *,
    content: bytes,
    filename: str,
    content_type: str | None,
    scope: str,
    code: str,
    latest: Artifact,
    target: str | Path,
    request_id: str,
) -> dict:
    from app.services.image_history import (
        PREFIX,
        archive_artifact,
        archive_file,
        sha256_file,
        upload_metadata,
    )

    target = Path(target)
    unit_key = f"{PREFIX[scope]}:{code}"
    if target.is_file():
        same = (
            latest
            if latest.path and Path(latest.path).resolve() == target.resolve()
            else None
        )
        archive_file(
            p,
            scope,
            unit_key,
            target,
            artifact_meta=(same.meta if same else None),
            artifact_id=(same.id if same else None),
            archived_reason="before_upload",
        )
    png, _size = _upload_to_png(content)
    _atomic_write_bytes(target, png)
    upload = upload_metadata(
        filename,
        content_type=content_type,
        original_bytes=content,
        stored_sha=sha256_file(target),
        request_id=request_id,
    )
    meta = dict(latest.meta or {})
    meta.update({"source": "upload", **upload})
    latest.meta = meta
    latest.path = str(target)
    await session.flush()
    archive_artifact(p, scope, unit_key, latest, archived_reason="uploaded")
    return {
        "scope": scope,
        "unit_key": unit_key,
        "artifact": latest,
        "target": target,
        "upload": upload,
    }


@router.post("/{project_id}/assets/hero/replace")
async def replace_hero_image(
    project_id: int,
    file: UploadFile = File(...),
    replace_path: str | None = Query(None),
    code: str | None = Query(None),
    item_index: int | None = Query(None, ge=1, le=999),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Заменить картинку ноды загрузкой и сделать её текущей версией.

    Предмет/герой получают новый артефакт с паспортом загрузки. Кадр/фон
    обновляют текущий артефакт. Предыдущий файл заранее уходит в общую историю.
    """
    from app.services.image_history import artifact_code

    p = _project_or_404(await session.get(Project, project_id))
    if not file.filename:
        raise HTTPException(status_code=400, detail="empty filename")
    ext = Path(file.filename).suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise HTTPException(status_code=400, detail="need image file (.png, .jpg, .webp)")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="empty file")

    clean_code = "".join(ch for ch in (code or "").strip() if ch.isalnum() or ch in "_-")[:24]
    request_id = uuid.uuid4().hex
    result: dict | None = None
    fallback_dest: Path | None = None

    if item_index:
        result = await _upload_item_image(
            session,
            p,
            content=content,
            filename=file.filename,
            content_type=file.content_type,
            item_index=int(item_index),
            request_id=request_id,
        )
    elif clean_code:
        result = await _upload_hero_image(
            session,
            p,
            content=content,
            filename=file.filename,
            content_type=file.content_type,
            code=clean_code,
            request_id=request_id,
        )
    else:
        if replace_path:
            candidate = Path(replace_path)
            if not candidate.is_absolute():
                candidate = Path(settings.data_dir) / replace_path
            try:
                candidate.resolve().relative_to(p.data_dir.resolve())
            except ValueError as e:
                raise HTTPException(status_code=400, detail="replace_path outside project") from e
            all_arts = (
                await session.execute(
                    select(Artifact).where(Artifact.project_id == p.id)
                )
            ).scalars().all()
            match = next(
                (
                    a
                    for a in all_arts
                    if a.path and Path(a.path).resolve() == candidate.resolve()
                ),
                None,
            )
            if match is not None:
                if match.kind == ArtifactKind.item_reference:
                    raw_idx = (match.meta or {}).get("item_index")
                    try:
                        idx = int(raw_idx) if raw_idx is not None else None
                    except (TypeError, ValueError):
                        idx = None
                    if idx:
                        result = await _upload_item_image(
                            session,
                            p,
                            content=content,
                            filename=file.filename,
                            content_type=file.content_type,
                            item_index=idx,
                            request_id=request_id,
                        )
                elif match.kind == ArtifactKind.hero_reference:
                    match_code = artifact_code("heroes", match.meta, match.path)
                    if match_code:
                        result = await _upload_hero_image(
                            session,
                            p,
                            content=content,
                            filename=file.filename,
                            content_type=file.content_type,
                            code=match_code,
                            request_id=request_id,
                        )
                elif match.kind == ArtifactKind.scene_image:
                    match_code = artifact_code("frames", match.meta, match.path)
                    if match_code:
                        rows = await _unit_artifact_rows(
                            session, p.id, "frames", match_code
                        )
                        latest = rows[0] if rows else None
                        if latest and latest.path:
                            result = await _upload_existing_image(
                                session,
                                p,
                                content=content,
                                filename=file.filename,
                                content_type=file.content_type,
                                scope="frames",
                                code=match_code,
                                latest=latest,
                                target=latest.path,
                                request_id=request_id,
                            )
                elif match.kind == ArtifactKind.background_reference:
                    match_code = artifact_code("backgrounds", match.meta, match.path)
                    if match_code:
                        rows = await _unit_artifact_rows(
                            session, p.id, "backgrounds", match_code
                        )
                        latest = rows[0] if rows else None
                        if latest:
                            safe_bg = (
                                "".join(
                                    ch
                                    for ch in match_code
                                    if ch.isalnum() or ch in "_-"
                                )[:64]
                                or "bg"
                            )
                            result = await _upload_existing_image(
                                session,
                                p,
                                content=content,
                                filename=file.filename,
                                content_type=file.content_type,
                                scope="backgrounds",
                                code=match_code,
                                latest=latest,
                                target=Path(p.data_dir) / "backgrounds" / f"{safe_bg}.png",
                                request_id=request_id,
                            )
            if result is None:
                fallback_dest = candidate
        else:
            stem = Path(file.filename).stem or "hero"
            fallback_dest = p.data_dir / "characters" / f"{stem}{ext}"

    if fallback_dest is not None:
        fallback_dest.parent.mkdir(parents=True, exist_ok=True)
        fallback_dest.write_bytes(content)
        await publish_project_event(
            project_id,
            event_type="project_updated",
            payload={"hero_replaced": str(fallback_dest.name)},
        )
        rel = _rel_path(str(fallback_dest))
        return {
            "path": str(fallback_dest),
            "preview_url": f"/api/files?path={fallback_dest}",
            "id": rel,
        }

    if result is None:
        raise HTTPException(status_code=400, detail="cannot resolve image target")
    target = Path(result["target"])
    artifact = result["artifact"]
    upload = result["upload"]
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={
            "image_uploaded": result["unit_key"],
            "hero_replaced": target.name,
        },
    )
    rel = _rel_path(str(target))
    return {
        "path": str(target),
        "preview_url": f"/api/files?path={target}",
        "id": rel,
        "unit_key": result["unit_key"],
        "artifact_id": artifact.id if artifact is not None else None,
        "image_sha256": upload.get("image_sha256"),
        "upload": upload,
    }


async def _wipe_hero_character_media(
    session: AsyncSession, p: Project, code: str
) -> tuple[int, list[str]]:
    from app.services.image_history import unit_lock

    async with unit_lock(p.id, "heroes", f"hero:{code}"):
        return await _wipe_hero_character_media_locked(session, p, code)


async def _wipe_hero_character_media_locked(
    session: AsyncSession, p: Project, code: str
) -> tuple[int, list[str]]:
    """Снести hero_reference артефакты и файлы одного персонажа (`c01`).

    Сначала каждый файл попадает в общую историю, только потом удаляется.
    """
    from app.services.image_history import archive_artifact, archive_file, artifact_code

    removed_artifacts = 0
    removed_files: list[str] = []
    arts = (
        await session.execute(
            select(Artifact).where(
                Artifact.project_id == p.id,
                Artifact.kind == ArtifactKind.hero_reference,
            )
        )
    ).scalars().all()
    # Классические герои лежат как hero_1_v1_*.png: имя файла не равно коду,
    # поэтому единицу берём из meta (excel_id / hero_index), а не из stem.
    matches = [
        a
        for a in arts
        if artifact_code("heroes", dict(a.meta or {}), a.path) == code
    ]
    archived_paths: set[str] = set()
    for a in matches:
        path = Path(a.path or "")
        archive_artifact(p, "heroes", f"hero:{code}", a, archived_reason="before_wipe")
        if path.is_file():
            archived_paths.add(str(path.resolve()))

    # Хвосты на диске, не попавшие в артефакты (старые прогоны, ручные копии).
    tail_files: list[Path] = []
    file_patterns = [f"{code}.*"]
    if code.startswith("c") and code[1:].isdigit():
        file_patterns.append(f"hero_{int(code[1:])}_*")
    for sub in ("characters", "hero"):
        folder = p.data_dir / sub
        if not folder.is_dir():
            continue
        for pattern in file_patterns:
            for f in folder.glob(pattern):
                if not f.is_file():
                    continue
                resolved = str(f.resolve())
                if resolved in archived_paths:
                    continue
                archive_file(
                    p,
                    "heroes",
                    f"hero:{code}",
                    f,
                    source="legacy",
                    archived_reason="before_wipe",
                )
                archived_paths.add(resolved)
                tail_files.append(f)

    for a in matches:
        path = Path(a.path or "")
        try:
            if path.is_file():
                path.unlink()
                if str(path) not in removed_files:
                    removed_files.append(str(path))
        except OSError as e:  # noqa: BLE001
            logger.warning("[#{}] hero {}: файл не удалён ({})", p.id, path, e)
        await session.delete(a)
        removed_artifacts += 1

    for f in tail_files:
        try:
            if f.is_file():
                f.unlink()
                if str(f) not in removed_files:
                    removed_files.append(str(f))
        except OSError as e:  # noqa: BLE001
            logger.warning("[#{}] hero {}: файл не удалён ({})", p.id, f, e)
    return removed_artifacts, removed_files


@router.delete("/{project_id}/hero/characters/{code}")
async def delete_hero_character(
    project_id: int,
    code: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Удалить персонажа: строку реестра, hero_reference артефакты и файлы.

    Результаты ноды собираются из артефактов и скана `characters/`, поэтому
    удалить только строку `entities` мало — картинка осталась бы на месте.
    """
    from app.models import Entity

    p = _project_or_404(await session.get(Project, project_id))
    clean = (code or "").strip()
    if not clean:
        raise HTTPException(status_code=400, detail="empty code")

    removed_entities = 0
    rows = (
        await session.execute(
            select(Entity).where(
                Entity.project_id == p.id,
                Entity.type == "character",
                Entity.code == clean,
            )
        )
    ).scalars().all()
    for en in rows:
        await session.delete(en)
        removed_entities += 1

    removed_artifacts, removed_files = await _wipe_hero_character_media(session, p, clean)

    await commit_with_retry(session)
    await publish_project_event(
        p.id,
        event_type="project_updated",
        payload={"hero_deleted": clean},
    )
    return {
        "ok": True,
        "code": clean,
        "removed_entities": removed_entities,
        "removed_artifacts": removed_artifacts,
        "removed_files": removed_files,
    }


@router.post("/{project_id}/hero/characters/{code}/regenerate")
async def regenerate_hero_character(
    project_id: int,
    code: str,
    body: RegenerateWithPromptBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Перегенерировать одного персонажа: снести его картинку и попросить шаг hero.

    Шаг сам решит, что рисовать: excel-режим добирает только персонажей без
    артефакта, классический — берёт первую неодобренную пару, поэтому для него
    кладём HITL-подсказку `regenerate` на нужный (hero_index, variation_index).

    Новый промт (проверка с перегенерацией) кладём в ``meta.vision_fix_hero``:
    именно его шаг hero подмешивает в начало промта следующей генерации, поэтому
    правка переживает и повторный ▶.
    """
    from sqlalchemy.orm.attributes import flag_modified

    from app.models import HITLDecision, HITLKind, HITLRequest

    p = _project_or_404(await session.get(Project, project_id))
    clean = (code or "").strip()
    if not clean:
        raise HTTPException(status_code=400, detail="empty code")
    if not clean.startswith("c") or not clean[1:].isdigit():
        raise HTTPException(status_code=400, detail="code must look like c01")
    hero_index = int(clean[1:])

    regen_prompt = (body.prompt or "").strip() if body else ""
    if regen_prompt:
        meta = dict(p.meta or {})
        fixes = meta.get("vision_fix_hero")
        fixes = dict(fixes) if isinstance(fixes, dict) else {}
        fixes[clean] = regen_prompt
        meta["vision_fix_hero"] = fixes
        p.meta = meta
        flag_modified(p, "meta")
        logger.info("[#{}] hero {}: новый промт из проверки ({} симв)", p.id, clean, len(regen_prompt))

    removed_artifacts, removed_files = await _wipe_hero_character_media(session, p, clean)

    meta = dict(p.meta or {})
    excel_mode = bool(meta.get("excel_hero") or meta.get("excel_hero_enabled"))
    if not excel_mode:
        session.add(
            HITLRequest(
                project_id=p.id,
                kind=HITLKind.approve_hero,
                decision=HITLDecision.regenerate,
                payload={
                    "hero_index": hero_index,
                    "variation_index": 1,
                    "source": "ui_regenerate_button",
                },
            )
        )

    await commit_with_retry(session)
    await publish_project_event(
        p.id,
        event_type="project_updated",
        payload={"hero_regenerate": clean},
    )
    # Кнопка «перегенерировать» раньше только сносила файл: в excel-режиме шаг
    # никто не запускал, и персонаж оставался без картинки до ручного ▶.
    # Живой случай 2026-11-16 (c08): картинка удаляется, новой нет.
    started = False
    if excel_mode:
        from app.services.project_steps import start_step
        from app.services.run_sync import sync_run_for_project

        try:
            await start_step(
                session,
                p,
                "hero",
                require_node_fsm=True,
                explicit_ui_start=True,
                queue_if_busy=True,
            )
            await commit_with_retry(session)
            await session.refresh(p)
            await sync_run_for_project(p.id)
            try:
                from app.services.pipeline_worker import wake_worker

                wake_worker()
            except Exception:  # noqa: BLE001
                logger.debug("[#{}] hero regenerate: wake_worker не поднял воркер", p.id)
            started = True
        except ValueError as e:
            logger.warning("[#{}] hero regenerate: шаг не запущен ({})", p.id, e)
    return {
        "ok": True,
        "code": clean,
        "hero_index": hero_index,
        "excel_mode": excel_mode,
        "removed_artifacts": removed_artifacts,
        "removed_files": removed_files,
        "started": started,
        "regen_prompt": regen_prompt or None,
    }


@router.get("/{project_id}/backgrounds")
async def list_background_images(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Карточки фонов: текст локации + PNG + действующий стиль, как карточки персонажей.

    Промт карточки отдаём готовым к рисованию (карточка + STYLE-блок стиля
    проекта), но генерацию не запускаем: это просмотр.
    """
    from app.services.plan_cinema import apply as plan_apply
    from app.services.plan_cinema.backgrounds_render import (
        background_path,
        build_background_prompt,
        style_state,
    )

    p = _project_or_404(await session.get(Project, project_id))
    from app.services.plan_cinema.background_sheets import expand_sheets

    rows = expand_sheets(await plan_apply.load_backgrounds(session, p))
    style = style_state(p)
    items: list[dict] = []
    for code in sorted((rows or {}).keys()):
        attrs = dict(rows[code] or {})
        path = background_path(p, code)
        exists = path.is_file() and path.stat().st_size > 32
        info = build_background_prompt(p, attrs)
        items.append(
            {
                "code": code,
                "название": str(attrs.get("название") or attrs.get("место") or ""),
                "описание": str(attrs.get("описание") or ""),
                "свет": str(attrs.get("свет") or ""),
                "время": str(attrs.get("время") or ""),
                "промт": str(attrs.get("промт") or attrs.get("prompt") or ""),
                "style": info.get("style") or None,
                "style_source": info.get("style_source") or None,
                "style_chars": int(info.get("style_chars") or 0),
                "final_prompt": info["prompt"],
                "final_prompt_chars": len(info["prompt"]),
                "final_prompt_trimmed": bool(info.get("trimmed")),
                "layout_reference": info.get("layout_reference") or {},
                "reference_required": bool(info.get("reference_required")),
                "location_code": attrs.get("location_code", code),
                "sheet_number": attrs.get("sheet_number"),
                "sheet_panels": attrs.get("sheet_panels", []),
                "file_path": str(path),
                "exists": exists,
                "size": path.stat().st_size if exists else 0,
                "preview_url": (
                    f"/api/files?path={path}{_file_version(str(path))}" if exists else None
                ),
                "regenerate_url": f"/api/projects/{project_id}/backgrounds/{code}/regenerate",
            }
        )
    return {
        "project_id": project_id,
        "dir": str(p.data_dir / "backgrounds"),
        "total": len(items),
        "ready": sum(1 for item in items if item["exists"]),
        "style": {
            "name": style.get("name"),
            "source": style.get("source"),
            "chars": style.get("chars", 0),
            "node_key": style.get("node_key"),
            "bound_variant": style.get("bound_variant"),
        },
        "items": items,
    }


@router.post("/{project_id}/backgrounds/{code}/regenerate")
async def regenerate_background_image(
    project_id: int,
    code: str,
    body: RegenerateWithPromptBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Перерисовать PNG одного фона: снести файл и нарисовать заново со стилем проекта.

    Новый промт (проверка с перегенерацией) — полный текст листа: сохраняем его
    в ``meta.background_prompt_overrides[code]`` и рисуем им. Пусто — прежнее
    поведение (промт из карточки/принятых видов). Сохранённый оверрайд читается
    и при обычном ▶, иначе повторная перерисовка вернула бы старый промт.
    """
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.plan_cinema import apply as plan_apply
    from app.services.plan_cinema.backgrounds_render import (
        background_path,
        build_background_prompt,
        record_artifact,
        remember_style,
        render_one,
    )

    p = _project_or_404(await session.get(Project, project_id))
    clean = (code or "").strip()
    from app.services.plan_cinema.background_sheets import expand_sheets

    regen_prompt = (body.prompt or "").strip() if body else ""
    if regen_prompt:
        meta = dict(p.meta or {})
        overrides = meta.get("background_prompt_overrides")
        overrides = dict(overrides) if isinstance(overrides, dict) else {}
        overrides[clean] = regen_prompt
        meta["background_prompt_overrides"] = overrides
        p.meta = meta
        flag_modified(p, "meta")
        logger.info("[#{}] фон {}: новый промт из проверки ({} симв)", p.id, clean, len(regen_prompt))

    rows = expand_sheets(await plan_apply.load_backgrounds(session, p))
    attrs = dict((rows or {}).get(clean) or {})
    if not attrs:
        raise HTTPException(status_code=404, detail=f"фона {clean} нет в реестре")
    # The separate Locations node owns this input; never generate it here.
    # Промт = карточка + STYLE-блок и явное назначение приложенного образца.
    info = build_background_prompt(p, attrs)
    overrides = (p.meta or {}).get("background_prompt_overrides")
    saved_prompt = str((overrides or {}).get(clean) or "").strip() if isinstance(overrides, dict) else ""
    prompt = regen_prompt or saved_prompt or str(info.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail=f"у фона {clean} пустой промт")
    path = background_path(p, clean)
    removed = False
    made = await render_one(
        session,
        p,
        code=clean,
        prompt=prompt,
        force=True,
        style=info.get("style") or None,
        preserve_prompt=bool(info.get("preserve_prompt")) or bool(regen_prompt or saved_prompt),
        layout_reference=info.get("layout_reference") or None,
    )
    if made is not None:
        await record_artifact(session, p, code=clean, path=made, extra={
            key: attrs[key] for key in ("location_code", "sheet_number", "sheet_panels", "source_key") if key in attrs
        })
        remember_style(p, info)
        await commit_with_retry(session)
    if made is not None:
        from app.services.node_sheet_check import notify_new_image

        notify_new_image(project_id, "backgrounds", f"bg:{clean}")
    await publish_project_event(
        p.id,
        event_type="project_updated",
        payload={"background_regenerate": clean, "ok": made is not None},
    )
    return {
        "ok": made is not None,
        "code": clean,
        "removed": removed,
        "file_path": str(path),
        "size": path.stat().st_size if path.is_file() else 0,
        "preview_url": f"/api/files?path={path}" if path.is_file() else None,
        "style": info.get("style") or None,
        "style_source": info.get("style_source") or None,
        "style_chars": int(info.get("style_chars") or 0),
        "final_prompt": prompt,
        "final_prompt_chars": len(prompt),
        "final_prompt_trimmed": bool(info.get("trimmed")),
        "layout_reference": info.get("layout_reference") or {},
    }


@router.post("/{project_id}/backgrounds/{code}/image")
async def replace_background_image(
    project_id: int,
    code: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Поставить свой PNG на место фона — кнопка «загрузить», как у персонажей.

    Код фона не меняется (``f01.png``): перезаписываем файл и обновляем
    артефакт ``background_reference``, чтобы UI увидел новую картинку без
    перегенерации.
    """
    from app.services.image_history import (
        archive_file,
        sha256_file,
        unit_lock,
        upload_metadata,
    )
    from app.services.plan_cinema import apply as plan_apply
    from app.services.plan_cinema.backgrounds_render import (
        background_path,
        record_artifact,
        style_state,
    )

    p = _project_or_404(await session.get(Project, project_id))
    clean = (code or "").strip()
    from app.services.plan_cinema.background_sheets import expand_sheets

    rows = expand_sheets(await plan_apply.load_backgrounds(session, p))
    if clean not in dict(rows or {}):
        raise HTTPException(status_code=404, detail=f"фона {clean} нет в реестре")
    if not file.filename:
        raise HTTPException(status_code=400, detail="empty filename")
    blob = await file.read()
    if not blob:
        raise HTTPException(status_code=400, detail="empty file")
    try:
        png, _size = _upload_to_png(blob)
    except Exception as e:  # noqa: BLE001 — не-картинка это 400, а не 500
        raise HTTPException(status_code=400, detail=f"not an image: {e}") from e
    path = background_path(p, clean)
    state = style_state(p)
    request_id = uuid.uuid4().hex
    async with unit_lock(p.id, "backgrounds", f"bg:{clean}"):
        latest_rows = await _unit_artifact_rows(session, p.id, "backgrounds", clean)
        latest = latest_rows[0] if latest_rows else None
        if path.is_file():
            same = (
                latest
                if latest
                and latest.path
                and Path(latest.path).resolve() == path.resolve()
                else None
            )
            archive_file(
                p,
                "backgrounds",
                f"bg:{clean}",
                path,
                artifact_meta=(same.meta if same else None),
                artifact_id=(same.id if same else None),
                archived_reason="before_upload",
            )
        _atomic_write_bytes(path, png)
        upload = upload_metadata(
            file.filename,
            content_type=file.content_type,
            original_bytes=blob,
            stored_sha=sha256_file(path),
            request_id=request_id,
        )
        await record_artifact(
            session,
            p,
            code=clean,
            path=path,
            extra={"source": "upload", "style": state.get("name") or "", **upload},
        )
        archive_file(
            p,
            "backgrounds",
            f"bg:{clean}",
            path,
            source="upload",
            extra=upload,
            archived_reason="uploaded",
        )
        await commit_with_retry(session)
    await publish_project_event(
        p.id,
        event_type="project_updated",
        payload={"background_replaced": clean, "image_uploaded": f"bg:{clean}"},
    )
    return {
        "ok": True,
        "code": clean,
        "path": str(path),
        "preview_url": f"/api/files?path={path}",
        "size": path.stat().st_size,
        "image_sha256": upload.get("image_sha256"),
        "upload": upload,
    }


@router.get("/{project_id}/backgrounds/{code}/prompt")
async def preview_background_prompt(
    project_id: int,
    code: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Итоговый промт фона без генерации: карточка + STYLE-блок стиля проекта."""
    from app.services.plan_cinema import apply as plan_apply
    from app.services.plan_cinema.backgrounds_render import build_background_prompt

    p = _project_or_404(await session.get(Project, project_id))
    clean = (code or "").strip()
    from app.services.plan_cinema.background_sheets import expand_sheets
    from app.services.plan_cinema.backgrounds_render import load_view_context

    raw_rows = await plan_apply.load_backgrounds(session, p)
    rows = expand_sheets(raw_rows)
    view_context = await load_view_context(session, p, raw_rows)
    if view_context:
        rows = expand_sheets(raw_rows, view_context=view_context)
    attrs = dict((rows or {}).get(clean) or {})
    if not attrs:
        raise HTTPException(status_code=404, detail=f"фона {clean} нет в реестре")
    info = build_background_prompt(p, attrs)
    return {
        "project_id": project_id,
        "code": clean,
        "card_prompt": info.get("card") or "",
        "card_chars": int(info.get("card_chars") or 0),
        "style": info.get("style") or None,
        "style_source": info.get("style_source") or None,
        "style_chars": int(info.get("style_chars") or 0),
        "final_prompt": info.get("prompt") or "",
        "final_prompt_chars": len(str(info.get("prompt") or "")),
        "final_prompt_trimmed": bool(info.get("trimmed")),
        "limit": int(info.get("limit") or 0),
    }


@router.get("/{project_id}/backgrounds/styles")
async def list_background_styles(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Варианты стиля для ноды «Фоны» и что выбрано сейчас (без генерации).

    Список — те же ``styles/style_*.md``, из которых выбирает нода «Стиль»;
    ``bound_variant`` — своя привязка ноды «Фоны», ``style`` — действующий стиль
    (привязка ноды, иначе выбранный вариант ноды «Стиль»).
    """
    from app.services import frame_style
    from app.services.plan_cinema.backgrounds_render import style_state

    p = _project_or_404(await session.get(Project, project_id))
    state = style_state(p)
    variants: list[dict] = []
    for name in frame_style.list_style_names():
        path = frame_style.style_path(name)
        if path is None:
            continue
        variants.append(
            {
                "name": name,
                "path": str(path),
                "chars": len(
                    frame_style.normalize_style_text(
                        path.read_text(encoding="utf-8", errors="replace")
                    )
                ),
            }
        )
    return {
        "project_id": project_id,
        "style": state,
        "variants": variants,
    }


@router.post("/{project_id}/backgrounds/style")
async def bind_background_style(
    project_id: int,
    payload: dict = Body(default_factory=dict),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Привязать вариант стиля к ноде «Фоны» — как слот ``style`` у «Персонажей».

    Без привязки нода берёт стиль проекта (выбранный вариант ноды «Стиль»).
    Пустой ``variant`` снимает привязку и возвращает наследование стиля проекта.
    """
    from app.services import frame_style
    from app.services.node_config import set_prompt_slot
    from app.services.plan_cinema.backgrounds_render import (
        STYLE_PROMPT_STEP,
        STYLE_SLOT_ID,
        backgrounds_node_key,
        style_state,
    )

    p = _project_or_404(await session.get(Project, project_id))
    node_key = backgrounds_node_key(p)
    if not node_key:
        raise HTTPException(status_code=400, detail="в графе проекта нет ноды «Фоны»")
    raw = str(payload.get("variant") or "").strip()
    variant = ""
    if raw:
        variant = frame_style.clean_style_name(raw)
        if frame_style.style_path(variant) is None:
            # Не файл styles/: пикер ноды «Фоны» показывает ту же библиотеку,
            # что у ноды «Стиль», — принимаем и имя промта из неё.
            from app.services.prompt_library import prompt_exists

            if not prompt_exists(STYLE_PROMPT_STEP, variant):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"стиля {raw!r} нет ни в {frame_style.styles_dir()}, "
                        f"ни среди промтов шага {STYLE_PROMPT_STEP}"
                    ),
                )
    meta = dict(p.meta or {})
    set_prompt_slot(meta, node_key, STYLE_SLOT_ID, variant or None)
    p.meta = meta
    state = style_state(p)
    await commit_with_retry(session)
    await publish_project_event(
        p.id,
        event_type="project_updated",
        payload={"background_style": variant or "", "style": state.get("name") or ""},
    )
    return {
        "ok": True,
        "project_id": project_id,
        "node_key": node_key,
        "bound_variant": state.get("bound_variant"),
        "style": state,
    }


async def _wipe_item_media(session: AsyncSession, p: Project, index: int) -> tuple[int, list[str]]:
    from app.services.image_history import unit_lock

    async with unit_lock(p.id, "items", f"item:predmet{index}"):
        return await _wipe_item_media_locked(session, p, index)


async def _wipe_item_media_locked(session: AsyncSession, p: Project, index: int) -> tuple[int, list[str]]:
    """Снести item_reference артефакты и файлы одного предмета (`predmetN`).

    Сначала каждый файл попадает в общую историю, только потом удаляется.
    Glob строго по ``predmet{index}``, иначе ``predmet1*`` задевал предмет 10.
    """
    from app.services.image_history import archive_artifact, archive_file

    removed_artifacts = 0
    removed_files: list[str] = []
    arts = (
        await session.execute(
            select(Artifact).where(
                Artifact.project_id == p.id,
                Artifact.kind == ArtifactKind.item_reference,
            )
        )
    ).scalars().all()
    matches = [a for a in arts if (a.meta or {}).get("item_index") == index]
    archived_paths: set[str] = set()
    for a in matches:
        path = Path(a.path or "")
        archive_artifact(p, "items", f"item:predmet{index}", a, archived_reason="before_wipe")
        if path.is_file():
            archived_paths.add(str(path.resolve()))

    item_files: list[Path] = []
    items_dir = p.data_dir / "items"
    if items_dir.is_dir():
        seen_files: set[str] = set()
        for pattern in (f"predmet{index}.png", f"predmet{index}_*"):
            for f in sorted(items_dir.glob(pattern)):
                if not f.is_file():
                    continue
                resolved = str(f.resolve())
                if resolved in seen_files:
                    continue
                seen_files.add(resolved)
                if resolved not in archived_paths:
                    archive_file(
                        p,
                        "items",
                        f"item:predmet{index}",
                        f,
                        source="legacy",
                        archived_reason="before_wipe",
                    )
                    archived_paths.add(resolved)
                item_files.append(f)

    for a in matches:
        path = Path(a.path or "")
        try:
            if path.is_file():
                path.unlink()
                if str(path) not in removed_files:
                    removed_files.append(str(path))
        except OSError as e:  # noqa: BLE001
            logger.warning("[#{}] item {}: файл не удалён ({})", p.id, path, e)
        await session.delete(a)
        removed_artifacts += 1

    # Файлы-алиасы и хвосты, которых нет в артефактах, тоже убираем после снимка.
    for f in item_files:
        try:
            if f.is_file():
                f.unlink()
                if str(f) not in removed_files:
                    removed_files.append(str(f))
        except OSError as e:  # noqa: BLE001
            logger.warning("[#{}] item {}: файл не удалён ({})", p.id, f, e)
    return removed_artifacts, removed_files


@router.post("/{project_id}/items/{index}/regenerate")
async def regenerate_item(
    project_id: int,
    index: int,
    body: RegenerateWithPromptBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Перегенерировать один предмет: снести его картинку, шаг items дорисует.

    `generate_items` пропускает индексы, у которых есть артефакт или файл
    `items/predmetN.png`, поэтому снос одного файла = точечная перерисовка.

    Новый промт (проверка с перегенерацией) кладём в ``item_descriptions``:
    шаг собирает промт как «стиль + Описание предмета (predmetN) + описание»,
    поэтому правка уезжает в следующую генерацию, а не теряется при ▶.
    """
    from sqlalchemy.orm.attributes import flag_modified

    p = _project_or_404(await session.get(Project, project_id))
    if index < 1:
        raise HTTPException(status_code=400, detail="index must be >= 1")

    regen_prompt = (body.prompt or "").strip() if body else ""
    if regen_prompt:
        descriptions = list(p.item_descriptions or [])
        if index > len(descriptions):
            raise HTTPException(status_code=404, detail=f"предмета {index} нет в списке предметов")
        descriptions[index - 1] = regen_prompt
        p.item_descriptions = descriptions
        flag_modified(p, "item_descriptions")
        logger.info("[#{}] item {}: новый промт из проверки ({} симв)", p.id, index, len(regen_prompt))

    removed_artifacts, removed_files = await _wipe_item_media(session, p, index)
    await commit_with_retry(session)
    await publish_project_event(
        p.id,
        event_type="project_updated",
        payload={"item_regenerate": index},
    )
    return {
        "ok": True,
        "index": index,
        "removed_artifacts": removed_artifacts,
        "removed_files": removed_files,
        "regen_prompt": regen_prompt or None,
    }


async def _shift_item_media(session: AsyncSession, p: Project, removed_index: int) -> tuple[int, list[str]]:
    """Сдвинуть предметы после удалённого: файлы `predmetN` и их артефакты.

    Индекс предмета — его позиция в `item_descriptions`, поэтому после удаления
    все последующие сдвигаются на единицу. Иначе картинка `predmet3` осталась бы
    привязанной к описанию, которое теперь стало вторым.
    """
    renamed: list[str] = []
    path_map: dict[str, str] = {}
    items_dir = p.data_dir / "items"
    if items_dir.is_dir():
        for f in sorted(items_dir.glob("predmet*")):
            if not f.is_file():
                continue
            stem = f.stem
            rest = stem[len("predmet") :]
            num_part, _, tail = rest.partition("_")
            if not num_part.isdigit():
                continue
            num = int(num_part)
            if num <= removed_index:
                continue
            new_name = f"predmet{num - 1}" + (f"_{tail}" if tail else "") + f.suffix
            new_path = f.with_name(new_name)
            try:
                f.rename(new_path)
            except OSError as e:  # noqa: BLE001
                logger.warning("[#{}] item shift: не удалось переименовать {} ({})", p.id, f, e)
                continue
            path_map[str(f)] = str(new_path)
            renamed.append(str(new_path))

    arts = (
        await session.execute(
            select(Artifact).where(
                Artifact.project_id == p.id,
                Artifact.kind == ArtifactKind.item_reference,
            )
        )
    ).scalars().all()
    touched = 0
    for a in arts:
        meta = dict(a.meta or {})
        idx = meta.get("item_index")
        if not isinstance(idx, int) or idx <= removed_index:
            continue
        meta["item_index"] = idx - 1
        meta["item_id"] = f"predmet{idx - 1}"
        a.meta = meta
        if a.path in path_map:
            a.path = path_map[a.path]
        touched += 1
    return touched, renamed


@router.delete("/{project_id}/items/{index}")
async def delete_item(
    project_id: int,
    index: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Удалить предмет: описание, его картинку и сдвинуть следующие.

    Как и у персонажей, одной строки мало: картинка (`items/predmetN*.png` и
    `item_reference` артефакт) иначе осталась бы в результатах ноды.
    """
    from sqlalchemy.orm.attributes import flag_modified

    p = _project_or_404(await session.get(Project, project_id))
    if index < 1:
        raise HTTPException(status_code=400, detail="index must be >= 1")

    descriptions = [d for d in list(p.item_descriptions or [])]
    has_description = index <= len(descriptions)
    removed_artifacts, removed_files = await _wipe_item_media(session, p, index)
    if not has_description and not removed_artifacts and not removed_files:
        raise HTTPException(status_code=404, detail=f"item {index} not found")

    if has_description:
        descriptions.pop(index - 1)
        p.item_descriptions = descriptions
        flag_modified(p, "item_descriptions")

    shifted_artifacts, renamed_files = await _shift_item_media(session, p, index)

    # Данные предметов в meta сдвигаются вместе с индексами.
    meta = dict(p.meta or {})
    attrs_map = meta.get("item_attrs")
    if isinstance(attrs_map, dict) and attrs_map:
        shifted: dict[str, Any] = {}
        for key, value in attrs_map.items():
            try:
                num = int(str(key))
            except (TypeError, ValueError):
                shifted[str(key)] = value
                continue
            if num == index:
                continue
            shifted[str(num - 1 if num > index else num)] = value
        meta["item_attrs"] = shifted
        p.meta = meta
        flag_modified(p, "meta")

    await commit_with_retry(session)
    await publish_project_event(
        p.id,
        event_type="project_updated",
        payload={"item_deleted": index},
    )
    return {
        "ok": True,
        "index": index,
        "removed_artifacts": removed_artifacts,
        "removed_files": removed_files,
        "shifted_artifacts": shifted_artifacts,
        "renamed_files": renamed_files,
        "remaining": len(descriptions),
    }


def _rel_path(path: str | None) -> str:
    if not path:
        return ""
    try:
        p = Path(path)
        data = Path(settings.data_dir).resolve()
        return str(p.resolve().relative_to(data))
    except Exception:
        return path


def _file_version(path: str | None, *, sep: str = "&") -> str:
    """Хвост ``v=<mtime>`` к URL файла.

    Без этого после перерисовки фона/персонажа браузер отдаёт старую картинку
    из кэша: URL тот же, а у миниатюр кэш был вообще immutable на год. С
    версией адрес меняется вместе с файлом — UI показывает свежий кадр сразу.
    """
    if not path:
        return ""
    try:
        return f"{sep}v={int(Path(path).stat().st_mtime)}"
    except OSError:
        return ""


@router.patch("/{project_id}/excel-gpt/{node_key}")
async def patch_excel_gpt_config(
    project_id: int,
    node_key: str,
    payload: dict,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.gpt_operator import patch_operator_config

    p = _project_or_404(await session.get(Project, project_id))
    # Новые поля оператора (+ legacy) через единый patch.
    op_keys = {
        "label",
        "inputSource",
        "uploadedFileName",
        "uploadedFileNames",
        "uploadedPreviewUrl",
        "slotIndex",
        "workMode",
        "role",
        "outputMode",
        "emitKinds",
        "useSnapshot",
        "takeFromEdges",
        "transport",
        "checkMode",
        "checkFix",
        "checkPromptSource",
    }
    if any(
        k in payload
        for k in (
            "role",
            "outputMode",
            "emitKinds",
            "useSnapshot",
            "takeFromEdges",
            "transport",
            "uploadedFileNames",
            "checkMode",
            "checkFix",
            "checkPromptSource",
        )
    ):
        resolved = patch_operator_config(p, node_key, {k: payload[k] for k in op_keys if k in payload})
        flag_modified(p, "meta")
        await commit_with_retry(session)
        return {"ok": True, "config": resolved.get("config") or {}, "resolve": resolved}

    meta = dict(p.meta or {})
    configs = dict(meta.get("excel_gpt_nodes") or {})
    cur = dict(configs.get(node_key) or {})
    for key in (
        "label",
        "inputSource",
        "uploadedFileName",
        "uploadedPreviewUrl",
        "slotIndex",
        "workMode",
    ):
        if key in payload:
            cur[key] = payload[key]
    configs[node_key] = cur
    meta["excel_gpt_nodes"] = configs
    meta["active_excel_gpt_node_key"] = node_key
    p.meta = meta
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return {"ok": True, "config": cur}


@router.get("/{project_id}/gpt-operator/{node_key}/resolve")
async def gpt_operator_resolve(
    project_id: int,
    node_key: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.gpt_operator import resolve_operator

    p = _project_or_404(await session.get(Project, project_id))
    return resolve_operator(p, node_key)


@router.patch("/{project_id}/gpt-operator/{node_key}")
async def gpt_operator_patch(
    project_id: int,
    node_key: str,
    payload: dict,
    session: AsyncSession = Depends(get_session),
) -> dict:
    import asyncio

    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.gpt_operator import patch_operator_config

    p = _project_or_404(await session.get(Project, project_id))
    body = dict(payload) if isinstance(payload, dict) else {}
    body.setdefault("transport", "api")
    resolved = patch_operator_config(p, node_key, body)
    flag_modified(p, "meta")
    # Пока воркер держит SQLite (hero/GPT/Outsee), commit может ждать/падать
    # database is locked — UI «Пульт» тогда висит с disabled кнопками.
    last_err: Exception | None = None
    for attempt in range(1, 6):
        try:
            await commit_with_retry(session)
            last_err = None
            break
        except OperationalError as e:
            last_err = e
            msg = str(e).lower()
            if "locked" not in msg and "busy" not in msg:
                raise
            await session.rollback()
            # Перечитать и заново применить patch после rollback.
            p = _project_or_404(await session.get(Project, project_id))
            resolved = patch_operator_config(p, node_key, body)
            flag_modified(p, "meta")
            await asyncio.sleep(0.35 * attempt)
    if last_err is not None:
        raise HTTPException(
            status_code=503,
            detail=(
                "БД занята воркером пайплайна (hero/картинки/GPT). "
                "Подождите 10–30 с и нажмите роль ещё раз — бэкенд жив."
            ),
        ) from last_err
    return {"ok": True, "resolve": resolved}


@router.patch("/{project_id}/canvas-edges/{edge_id}")
async def patch_canvas_edge_kind(
    project_id: int,
    edge_id: str,
    payload: dict,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.gpt_operator import normalize_edge_kind, set_edge_kind_in_canvas

    p = _project_or_404(await session.get(Project, project_id))
    kind = normalize_edge_kind((payload or {}).get("kind"))
    updated = set_edge_kind_in_canvas(p, edge_id, kind)
    if updated is None:
        raise HTTPException(status_code=404, detail="edge not found in canvas_graph")
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return {"ok": True, "edge": updated}


@router.post("/{project_id}/excel-gpt/{node_key}/upload")
async def upload_excel_gpt_file(
    project_id: int,
    node_key: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.excel_gpt_node import (
        is_allowed_upload_filename,
        node_config,
        upload_dir,
        upload_file_path,
    )
    from app.services.gpt_operator import save_check_agent_file

    p = _project_or_404(await session.get(Project, project_id))
    if not file.filename:
        raise HTTPException(status_code=400, detail="need filename")
    safe_name = Path(file.filename).name
    if not is_allowed_upload_filename(safe_name):
        raise HTTPException(
            status_code=400,
            detail="нужен файл .xlsx/.txt/.md/.json/.csv/.pdf/.png/.jpg/.webp/.mp4/.webm…",
        )
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="empty file")

    ext = Path(safe_name).suffix.lower()
    cfg_before = node_config(p, node_key)
    # Режим «Проверка»: .txt/.md = критерии агента, не входные данные.
    # Иначе «загрузил промт» лежит во вложениях, а отчёт всё ещё по старому builtin.
    if bool(cfg_before.get("checkMode")) and ext in {".txt", ".md"}:
        try:
            result = save_check_agent_file(p, node_key, original_name=safe_name, content=content)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        flag_modified(p, "meta")
        await commit_with_retry(session)
        return {
            "ok": True,
            "fileName": result["fileName"],
            "path": result["path"],
            "chars": result.get("chars"),
            "usedAsCheckAgent": True,
            "isImage": False,
            "preview_url": None,
            "uploadedFileNames": list(
                (result.get("resolve") or {}).get("config", {}).get("uploadedFileNames") or []
            ),
            "resolve": result.get("resolve"),
        }

    dest_dir = upload_dir(p, node_key)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_file_path(p, node_key, safe_name)
    dest.write_bytes(content)
    # mtime новее старого снимка → preview берёт upload
    try:
        import os
        import time

        now = time.time()
        os.utime(dest, (now, now))
    except OSError:
        pass

    is_image = ext in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
    is_xlsx = ext in {".xlsx", ".xlsm", ".xls"}
    preview = f"/api/files?path={dest}" if is_image or ext in {".mp4", ".webm", ".txt", ".md"} else None

    from app.services.node_xlsx_snapshot import clear_bound_snapshot

    clear_bound_snapshot(p, node_key)

    meta = dict(p.meta or {})
    configs = dict(meta.get("excel_gpt_nodes") or {})
    cur = dict(configs.get(node_key) or {})
    cur["inputSource"] = "image" if is_image else "upload"
    cur["uploadedFileName"] = safe_name
    # Every upload replaces this node's active input. Keep previous files on
    # disk for backups; only this explicit list participates in resolution.
    names = [safe_name]
    cur["takeFromEdges"] = False
    cur["uploadedFileNames"] = names
    cur["uploadedPreviewUrl"] = preview
    cur["transport"] = "api"
    cur["label"] = safe_name
    configs[node_key] = cur
    meta["excel_gpt_nodes"] = configs
    meta["active_excel_gpt_node_key"] = node_key
    p.meta = meta
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return {
        "ok": True,
        "fileName": safe_name,
        "path": str(dest),
        "isImage": is_image,
        "preview_url": preview,
        "uploadedFileNames": names,
        "usedAsCheckAgent": False,
        "replacedXlsx": is_xlsx,
        "takeFromEdges": False,
        "inputSource": cur.get("inputSource"),
    }


@router.post("/{project_id}/gpt-operator/{node_key}/check-agent")
async def upload_check_agent_file(
    project_id: int,
    node_key: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Загрузить .txt/.md агента проверки (режим «Готовый агент»)."""
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.gpt_operator import save_check_agent_file

    p = _project_or_404(await session.get(Project, project_id))
    if not file.filename:
        raise HTTPException(status_code=400, detail="need filename")
    content = await file.read()
    try:
        result = save_check_agent_file(p, node_key, original_name=file.filename, content=content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return result


@router.delete("/{project_id}/gpt-operator/{node_key}/check-agent")
async def delete_check_agent_file(
    project_id: int,
    node_key: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сбросить загруженный агент → снова builtin из prompts/check_operator."""
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.gpt_operator import clear_check_agent_file

    p = _project_or_404(await session.get(Project, project_id))
    result = clear_check_agent_file(p, node_key)
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return result


@router.get("/{project_id}/gpt-operator/{node_key}/check-agent")
async def get_check_agent_file(
    project_id: int,
    node_key: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Текст агента проверки (свой файл или builtin) — кнопка «Просмотр» в Studio."""
    from app.services.gpt_operator import load_check_agent_view

    p = _project_or_404(await session.get(Project, project_id))
    view = load_check_agent_view(p, node_key)
    if view is None:
        raise HTTPException(
            status_code=404,
            detail="агент не найден — загрузите .txt или проведите стрелку от результата",
        )
    return view


@router.get("/{project_id}/gpt-operator/{node_key}/check-prompt-preview")
async def get_check_prompt_preview(
    project_id: int,
    node_key: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Финальный master-промт проверки ровно как при запуске — просмотр в Studio."""
    from pathlib import Path

    from app.orchestrator.steps.enrich_xlsx import _get_accompanying_text
    from app.services.excel_gpt_node import EXCEL_GPT_STEP_CODE
    from app.services.gpt_operator import (
        append_vision_hint_for_upstream,
        assemble_check_agent_prompt,
        assemble_check_master_prompt,
        collect_source_prompts,
        operator_config,
        resolve_check_report_format,
        resolve_operator,
        sanitize_check_reviewer_notes,
    )

    p = _project_or_404(await session.get(Project, project_id))
    cfg = operator_config(p, node_key)
    if not bool(cfg.get("checkMode")):
        raise HTTPException(status_code=400, detail="у ноды не включена «Проверка»")
    check_fix = bool(cfg.get("checkFix", True))
    cps = str(cfg.get("checkPromptSource") or "upstream").strip().lower()
    if cps not in ("upstream", "agent"):
        cps = "upstream"

    resolved = resolve_operator(p, node_key)
    img_ext = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
    has_vision = any(
        Path(str(f.get("name") or f.get("path") or "")).suffix.lower() in img_ext
        for f in (resolved.get("files") or [])
        if f.get("ok")
    )
    db_sot = not has_vision
    accompanying = _get_accompanying_text(p, EXCEL_GPT_STEP_CODE)
    reviewer_notes = sanitize_check_reviewer_notes(accompanying or "")
    report_fmt, _ = resolve_check_report_format(p, node_key)

    if cps == "agent":
        master, agent_step = assemble_check_agent_prompt(
            p,
            node_key,
            check_fix=check_fix,
            reviewer_notes=reviewer_notes,
            report_format=report_fmt,
            db_sot=db_sot,
        )
        source = f"agent:{agent_step}" if agent_step else "agent"
    else:
        sources = collect_source_prompts(p, node_key)
        ok_sources = [s for s in sources if s.get("ok")]
        if not ok_sources:
            raise HTTPException(status_code=404, detail="нет исходного промта для проверки")
        master = assemble_check_master_prompt(
            ok_sources,
            check_fix=check_fix,
            reviewer_notes=reviewer_notes,
            report_format=report_fmt,
            db_sot=db_sot,
        )
        source = ",".join(str(s.get("nodeKey") or "") for s in ok_sources)
    master = append_vision_hint_for_upstream(p, node_key, master)
    return {
        "text": master,
        "chars": len(master),
        "mode": "fix" if check_fix else "report_only",
        "checkPromptSource": cps,
        "source": source,
        "dbSot": db_sot,
    }


@router.get("/{project_id}/gpt-operator/{node_key}/source-prompt")
async def get_gpt_operator_source_prompt(
    project_id: int,
    node_key: str,
    source: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Текст мастер-промта ноды-источника (критерии проверки) — просмотр в Studio."""
    from app.services.gpt_operator import collect_source_prompts

    p = _project_or_404(await session.get(Project, project_id))
    for s in collect_source_prompts(p, node_key):
        if str(s.get("nodeKey") or "") == source:
            if not s.get("ok"):
                raise HTTPException(
                    status_code=404,
                    detail=str(s.get("error") or "промт не прочитан"),
                )
            return {
                "nodeKey": source,
                "variant": s.get("variant"),
                "chars": int(s.get("chars") or 0),
                "text": str(s.get("text") or ""),
            }
    raise HTTPException(status_code=404, detail="источник не найден")


@router.post("/{project_id}/excel-gpt/remap-keys")
async def remap_excel_gpt_keys(
    project_id: int,
    payload: dict,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.excel_gpt_node import remap_node_keys_in_meta

    p = _project_or_404(await session.get(Project, project_id))
    raw = payload.get("mapping")
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="mapping dict required")
    mapping = {str(k): str(v) for k, v in raw.items() if k and v}
    remapped = remap_node_keys_in_meta(p, mapping)
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return {"ok": True, "remapped": remapped}


@router.get("/{project_id}/storage/{node_key}/resolve")
async def storage_resolve(
    project_id: int,
    node_key: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Прочитать/досинковать файлы хранилища без UPDATE projects (anti-lock)."""
    from app.services.storage_node import resolve_storage

    p = _project_or_404(await session.get(Project, project_id))
    # touch_project_meta=False: иначе GET держит write-lock и UI лагает на GPT.
    return resolve_storage(p, node_key, touch_project_meta=False)


@router.patch("/{project_id}/storage/{node_key}")
async def storage_patch(
    project_id: int,
    node_key: str,
    payload: dict,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.storage_node import patch_config, resolve_storage

    p = _project_or_404(await session.get(Project, project_id))
    body = dict(payload) if isinstance(payload, dict) else {}
    cfg = patch_config(p, node_key, body)
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return {"ok": True, "config": cfg, "resolve": resolve_storage(p, node_key, auto_sync=False)}


@router.post("/{project_id}/storage/{node_key}/sync")
async def storage_sync(
    project_id: int,
    node_key: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Забрать файлы с входящих стрелок в папку этой ноды."""
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.storage_node import sync_from_edges

    p = _project_or_404(await session.get(Project, project_id))
    result = sync_from_edges(p, node_key)
    flag_modified(p, "meta")
    await commit_with_retry(session)
    return {"ok": True, **result}


@router.post("/{project_id}/storage/{node_key}/upload")
async def storage_upload(
    project_id: int,
    node_key: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.storage_node import resolve_storage, save_upload

    p = _project_or_404(await session.get(Project, project_id))
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="пустой файл")
    dest = save_upload(p, node_key, file.filename or "upload.bin", raw)
    return {
        "ok": True,
        "fileName": dest.name,
        "path": str(dest),
        "resolve": resolve_storage(p, node_key),
    }


@router.delete("/{project_id}/storage/{node_key}/files")
async def storage_clear_files(
    project_id: int,
    node_key: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.storage_node import clear_storage, resolve_storage

    p = _project_or_404(await session.get(Project, project_id))
    n = clear_storage(p, node_key)
    return {"ok": True, "removed": n, "resolve": resolve_storage(p, node_key)}


@router.get("/{project_id}/storage/{node_key}/download.zip")
async def storage_download_zip(
    project_id: int,
    node_key: str,
    session: AsyncSession = Depends(get_session),
):
    """Скачать все файлы хранилища одним zip."""
    from fastapi.responses import FileResponse

    from app.services.storage_node import build_storage_zip

    p = _project_or_404(await session.get(Project, project_id))
    try:
        path = build_storage_zip(p, node_key)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    safe_key = "".join(c if c.isalnum() or c in "-_" else "_" for c in node_key)[:40]
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"storage_{safe_key}.zip",
    )


@router.post("/parents/disable-auto-mode")
async def disable_auto_mode_all_parents(
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Выключить автопродвижение у всех родительских проектов (воркер перестанет сам жать шаги)."""
    from app.services.mass_factory import mass_parent_id

    rows = (await session.execute(select(Project))).scalars().all()
    disabled = 0
    for p in rows:
        if mass_parent_id(p) is not None:
            continue
        if p.auto_mode:
            p.auto_mode = False
            disabled += 1
            await publish_project_event(
                p.id,
                event_type="project_updated",
                payload={"auto_mode": False},
            )
    await commit_with_retry(session)
    return {"parents_total": sum(1 for p in rows if mass_parent_id(p) is None), "disabled": disabled}


@router.get("/audio-align/methods")
async def audio_align_methods_list() -> dict:
    """Список методик разбора аудио → R15 (A/B в Studio)."""
    from app.services.audio_align_methods import list_align_methods

    return {"methods": list_align_methods()}


@router.get("/{project_id}/asr-words")
async def project_asr_words(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Word-level транскрибация из БД (таблица asr_words)."""
    from app.services.asr_words_store import asr_words_to_dicts, load_project_asr_words

    _project_or_404(await session.get(Project, project_id))
    rows = await load_project_asr_words(session, project_id)
    words = asr_words_to_dicts(rows)
    run_uuid = words[0]["run_uuid"] if words else None
    backend = words[0]["backend"] if words else None
    return {
        "project_id": project_id,
        "count": len(words),
        "run_uuid": run_uuid,
        "backend": backend,
        "words": words,
    }


@router.post("/{project_id}/audio-align")
async def audio_align_start(
    project_id: int,
    method: str = Query("auto"),
    force_asr: bool = Query(False),
    run_assemble: bool = Query(True),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Кнопка «Разбор аудио» — выбранная методика → R15 → assemble в фоне."""
    from app.services.audio_align_job import get_audio_align_job, spawn_audio_align_job
    from app.services.audio_align_methods import resolve_align_method
    from app.services.project_control import clear_user_stop_gate
    from app.services.step_cancel import clear_stop

    try:
        method_id = resolve_align_method(method)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    p = _project_or_404(await session.get(Project, project_id))
    job = get_audio_align_job(p)
    if job.get("status") == "running":
        return {"started": False, "already_running": True, "job": job}

    clear_user_stop_gate(p)
    clear_stop(project_id)
    await session.flush()
    spawn_audio_align_job(
        project_id,
        method=method_id,
        force_asr=force_asr,
        run_assemble=run_assemble,
    )
    return {
        "started": True,
        "job": {"status": "running", "method": method_id},
    }


@router.get("/{project_id}/audio-align/status")
async def audio_align_status(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.audio_align_job import get_audio_align_job

    p = _project_or_404(await session.get(Project, project_id))
    last = None
    if isinstance(p.meta, dict):
        last = p.meta.get("audio_align_last")
    return {"job": get_audio_align_job(p), "last": last}


# --- Проверка картинок монтажа (docs/MONTAGE-IMAGE-CHECK.md §9) ---


class MontageCheckRunBody(BaseModel):
    """Тело POST /montage-board/check/run: всё, кадры или сцена."""

    frame_numbers: list[int] | None = None
    scene: int | None = None
    kind: str | None = None


class MontageCheckApplyImageBody(BaseModel):
    """Тело POST /montage-board/check/apply-image."""

    frame_number: int
    file: str


def _montage_check_frames(results: dict) -> list[dict]:
    """``frames`` из meta: ключ — номер кадра, отдаём списком по возрастанию."""
    frames: list[dict] = []
    for key, raw in (results or {}).items():
        if not isinstance(raw, dict):
            continue
        try:
            frame_number = int(raw.get("frame_number") or key)
        except (TypeError, ValueError):
            continue
        item = dict(raw)
        item["frame_number"] = frame_number
        frames.append(item)
    frames.sort(key=lambda item: item["frame_number"])
    return frames


def _montage_check_history(items: list[dict]) -> list[dict]:
    """История версий: добавляем ``url`` превью, если meta его не хранит."""
    out: list[dict] = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        path = str(item.get("path") or "")
        if not item.get("url") and path:
            try:
                target = Path(path)
                if target.is_file():
                    item["url"] = (
                        f"/api/files?path={quote(str(target), safe='')}"
                        f"&v={int(target.stat().st_mtime)}"
                    )
            except OSError:
                pass
        out.append(item)
    return out


@router.get("/{project_id}/montage-board/check")
async def montage_board_check(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Проверка картинок: настройки, агенты, job, вердикты по кадрам, история, итог."""
    from app.services.montage_check_job import get_image_check_job
    from app.services.montage_check_meta import (
        list_agents,
        read_history,
        read_results,
        read_settings,
        summary_of,
    )

    p = _project_or_404(await session.get(Project, project_id))
    results = read_results(p) or {}
    return {
        "settings": read_settings(p),
        "agents": list_agents(),
        "job": get_image_check_job(p),
        "frames": _montage_check_frames(results),
        "history": _montage_check_history(read_history(p)),
        "summary": summary_of(results),
    }


@router.get("/{project_id}/montage-board/check/status")
async def montage_board_check_status(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Лёгкий polling статуса прогона проверки."""
    from app.services.montage_check_job import get_image_check_job

    p = _project_or_404(await session.get(Project, project_id))
    return {"job": get_image_check_job(p)}


@router.post("/{project_id}/montage-board/check/run")
async def montage_board_check_run(
    project_id: int,
    body: MontageCheckRunBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Запуск проверки картинок в фоне: весь проект, кадры или сцена."""
    from app.services.montage_check_job import get_image_check_job, spawn_image_check_job
    from app.services.montage_check_meta import read_settings

    payload = body or MontageCheckRunBody()
    p = _project_or_404(await session.get(Project, project_id))
    kind = str(payload.kind or (read_settings(p) or {}).get("kind") or "images").strip().lower()
    if kind == "video":
        raise HTTPException(status_code=400, detail="проверка видео ещё не включена")
    if kind != "images":
        raise HTTPException(status_code=400, detail=f"неизвестная механика проверки: {kind}")

    job = get_image_check_job(p)
    if job.get("status") == "running":
        return {"started": False, "already_running": True, "job": job}

    spawn_image_check_job(project_id, frame_numbers=payload.frame_numbers, scene=payload.scene)
    return {
        "started": True,
        "job": {
            "status": "running",
            "kind": kind,
            "frame_numbers": payload.frame_numbers,
            "scene": payload.scene,
        },
    }


@router.post("/{project_id}/montage-board/check/settings")
async def montage_board_check_settings(
    project_id: int,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Частичный патч настроек проверки; неизвестный kind/mode → 400."""
    from app.services.montage_check_meta import write_settings

    p = _project_or_404(await session.get(Project, project_id))
    try:
        updated = write_settings(p, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await commit_with_retry(session)
    return {"settings": updated}


@router.post("/{project_id}/montage-board/check/apply-image")
async def montage_board_check_apply_image(
    project_id: int,
    body: MontageCheckApplyImageBody = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """«Поставить»: выбранная из истории версия картинки становится активной."""
    from app.services.montage_check_images import apply_history_image

    p = _project_or_404(await session.get(Project, project_id))
    try:
        result = await apply_history_image(session, p, body.frame_number, body.file)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await commit_with_retry(session)
    image_url = None
    if isinstance(result, dict):
        image_url = result.get("image_url") or result.get("url")
    return {"ok": True, "frame_number": body.frame_number, "image_url": image_url}


@router.post("/{project_id}/montage-board/check/cancel")
async def montage_board_check_cancel(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Остановить прогон проверки."""
    from app.services.montage_check_job import cancel_image_check_job

    _project_or_404(await session.get(Project, project_id))
    return {"cancelled": await cancel_image_check_job(project_id)}


class NodeCheckRunBody(BaseModel):
    """Тело POST /node-check/{scope}/run: какие единицы проверять и каким агентом."""

    #: Пусто — проверить всё, что есть в ноде.
    unit_keys: list[str] | None = None
    #: Вариант агента из ``prompts/check_sheets/<scope>/``; пусто — default.
    agent: str | None = None
    #: Пока механика без перегенерации: считаем вердикты и проблемы.
    check_only: bool = True



class NodeCheckApplyBody(BaseModel):
    """Тело POST /node-check/{scope}/apply: какую единицу и каким промтом перерисовать."""

    #: Ключ единицы из проверки: ``loc:f16``, ``hero:c03``, ``bg:f22``.
    unit_key: str
    #: Полный новый промт; пусто — перерисовать сохранённым промтом.
    regen_prompt: str | None = None



# --- Проверка картинок по нодам: локации, персонажи, фоны ---


def _node_check_scope_or_400(scope: str) -> str:
    from app.services.node_sheet_check import SCOPES

    name = (scope or "").strip().lower()
    if name not in SCOPES:
        raise HTTPException(
            status_code=404,
            detail=f"нет проверки для ноды «{scope}» (есть: {', '.join(SCOPES)})",
        )
    return name


@router.get("/{project_id}/node-check/{scope}")
async def node_check_get(
    project_id: int,
    scope: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Единицы ноды + последние вердикты + статус прогона (для панели «Проверка»)."""
    from app.services.node_sheet_check import get_payload

    name = _node_check_scope_or_400(scope)
    p = _project_or_404(await session.get(Project, project_id))
    return await get_payload(session, p, name)


@router.get("/{project_id}/node-check/{scope}/status")
async def node_check_status(
    project_id: int,
    scope: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Лёгкий polling статуса прогона."""
    from app.services.node_sheet_check import read_scope_state

    name = _node_check_scope_or_400(scope)
    p = _project_or_404(await session.get(Project, project_id))
    return {"job": read_scope_state(p, name)["job"]}


@router.post("/{project_id}/node-check/{scope}/run")
async def node_check_run(
    project_id: int,
    scope: str,
    body: NodeCheckRunBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Запуск проверки ноды в фоне: вердикты по единицам, картинки не трогаем."""
    from app.services.node_sheet_check import is_running, read_scope_state, spawn_check

    name = _node_check_scope_or_400(scope)
    payload = body or NodeCheckRunBody()
    p = _project_or_404(await session.get(Project, project_id))
    if is_running(project_id, name):
        return {"started": False, "already_running": True, "job": read_scope_state(p, name)["job"]}
    agent = (payload.agent or "default").strip() or "default"
    spawn_check(project_id, name, payload.unit_keys, agent)
    return {
        "started": True,
        "already_running": False,
        "job": {"status": "running", "starter": "api", "agent": agent},
    }


@router.post("/{project_id}/node-check/{scope}/cancel")
async def node_check_cancel(
    project_id: int,
    scope: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Остановить прогон проверки ноды."""
    from app.services.node_sheet_check import cancel_check

    name = _node_check_scope_or_400(scope)
    _project_or_404(await session.get(Project, project_id))
    return {"cancelled": await cancel_check(project_id, name)}


def _node_check_settings_patch(body: Any, scope: str) -> dict[str, Any]:
    """Проверить присланную правку настроек проверки; мусор — 400, не тихий дефолт.

    ``node_sheet_check.normalize_settings`` умеет молча приводить мусор к
    дефолтам (это правильно для чтения старых проектов), но API обязан сказать
    «не понял» явно: иначе UI молча покажет не то, что человек ввёл.
    """
    from app.services.node_sheet_check import (
        CUSTOM_ID_RE,
        MAX_CUSTOM_MECHANICS,
        MAX_CYCLES,
        MAX_RULE_CHARS,
        MECHANICS,
        MIN_CYCLES,
        MODES,
        SEVERITIES,
        list_agents,
    )

    if not isinstance(body, dict) or not body:
        raise HTTPException(status_code=400, detail="пустые настройки проверки")
    allowed = {
        "mode",
        "auto_check",
        "max_cycles",
        "agent",
        "mechanics",
        "severity",
        "thresholds",
        "best_variant_mode",
        "rule_texts",
        "custom_mechanics",
    }
    unknown = sorted(str(key) for key in body if str(key) not in allowed)
    if unknown:
        raise HTTPException(status_code=400, detail=f"неизвестные поля настроек: {', '.join(unknown)}")
    patch: dict[str, Any] = {}
    if "best_variant_mode" in body:
        if body["best_variant_mode"] not in ("auto", "confirm"):
            raise HTTPException(status_code=400, detail="best_variant_mode: допустимо auto или confirm")
        patch["best_variant_mode"] = body["best_variant_mode"]
    if "thresholds" in body:
        import math

        raw = body["thresholds"]
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail="thresholds: нужен объект id → число 0..100")
        known = {item["id"] for item in MECHANICS.get(scope, [])}
        thresholds = {}
        for key, value in raw.items():
            if key not in known and not CUSTOM_ID_RE.fullmatch(str(key)):
                raise HTTPException(status_code=400, detail=f"thresholds: неизвестная механика {key}")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
                raise HTTPException(status_code=400, detail=f"thresholds.{key}: нужно число 0..100")
            thresholds[key] = value
        patch["thresholds"] = thresholds
    if "mode" in body:
        mode = str(body["mode"] or "").strip().lower()
        if mode not in MODES:
            raise HTTPException(status_code=400, detail=f"mode: допустимо {', '.join(MODES)}")
        patch["mode"] = mode
    if "auto_check" in body:
        auto_check = body["auto_check"]
        if not isinstance(auto_check, bool):
            raise HTTPException(status_code=400, detail="auto_check: нужно true или false")
        patch["auto_check"] = auto_check
    if "max_cycles" in body:
        max_cycles = body["max_cycles"]
        if isinstance(max_cycles, bool) or not isinstance(max_cycles, int):
            raise HTTPException(
                status_code=400,
                detail=f"max_cycles: нужно целое число {MIN_CYCLES}..{MAX_CYCLES}",
            )
        if not MIN_CYCLES <= max_cycles <= MAX_CYCLES:
            raise HTTPException(
                status_code=400,
                detail=f"max_cycles: допустимо {MIN_CYCLES}..{MAX_CYCLES}",
            )
        patch["max_cycles"] = max_cycles
    if "agent" in body:
        agent = str(body["agent"] or "").strip()
        if not agent:
            raise HTTPException(status_code=400, detail="agent: пустое имя агента")
        available = list_agents(scope)
        if available and agent not in available:
            raise HTTPException(
                status_code=400,
                detail=f"agent: нет такого агента у ноды {scope} (есть: {', '.join(available)})",
            )
        patch["agent"] = agent
    if "mechanics" in body:
        raw_mechanics = body["mechanics"]
        if not isinstance(raw_mechanics, dict):
            raise HTTPException(status_code=400, detail="mechanics: нужен объект id → true/false")
        known = {item["id"] for item in MECHANICS.get(scope, [])}
        mechanics: dict[str, bool] = {}
        for key, value in raw_mechanics.items():
            name = str(key or "").strip()
            if name not in known:
                raise HTTPException(
                    status_code=400,
                    detail=f"mechanics: у ноды {scope} нет механики «{name}»",
                )
            if not isinstance(value, bool):
                raise HTTPException(status_code=400, detail=f"mechanics.{name}: нужно true или false")
            mechanics[name] = value
        patch["mechanics"] = mechanics
    if "severity" in body:
        raw_severity = body["severity"]
        if not isinstance(raw_severity, dict):
            raise HTTPException(status_code=400, detail="severity: нужен объект id → critical/attention/ignore")
        known = {item["id"] for item in MECHANICS.get(scope, [])}
        severity: dict[str, str] = {}
        for key, value in raw_severity.items():
            name = str(key or "").strip()
            if name not in known:
                raise HTTPException(
                    status_code=400,
                    detail=f"severity: у ноды {scope} нет механики «{name}»",
                )
            level = str(value or "").strip().lower()
            if level not in SEVERITIES:
                raise HTTPException(
                    status_code=400,
                    detail=f"severity.{name}: допустимо {', '.join(SEVERITIES)}",
                )
            severity[name] = level
        patch["severity"] = severity
    if "rule_texts" in body:
        raw_rules = body["rule_texts"]
        if not isinstance(raw_rules, dict):
            raise HTTPException(status_code=400, detail="rule_texts: нужен объект id → текст правила")
        known = {item["id"] for item in MECHANICS.get(scope, [])}
        rule_texts: dict[str, str] = {}
        for key, value in raw_rules.items():
            name = str(key or "").strip()
            if name not in known:
                raise HTTPException(
                    status_code=400,
                    detail=f"rule_texts: у ноды {scope} нет механики «{name}»",
                )
            text = str(value or "").strip()
            if not text:
                raise HTTPException(status_code=400, detail=f"rule_texts.{name}: пустой текст правила")
            if len(text) > MAX_RULE_CHARS:
                raise HTTPException(
                    status_code=400,
                    detail=f"rule_texts.{name}: текст длиннее {MAX_RULE_CHARS} символов",
                )
            rule_texts[name] = text
        patch["rule_texts"] = rule_texts
    if "custom_mechanics" in body:
        raw_custom = body["custom_mechanics"]
        if not isinstance(raw_custom, list):
            raise HTTPException(
                status_code=400,
                detail="custom_mechanics: нужен список {title, rule, severity}",
            )
        if len(raw_custom) > MAX_CUSTOM_MECHANICS:
            raise HTTPException(
                status_code=400,
                detail=f"custom_mechanics: не больше {MAX_CUSTOM_MECHANICS} своих правил",
            )
        custom: list[dict[str, Any]] = []
        for index, item in enumerate(raw_custom, start=1):
            if not isinstance(item, dict):
                raise HTTPException(status_code=400, detail="custom_mechanics: элемент не объект")
            title = str(item.get("title") or "").strip()
            rule = str(item.get("rule") or "").strip()
            if not title:
                raise HTTPException(status_code=400, detail="custom_mechanics: пустое название правила")
            if not rule:
                raise HTTPException(status_code=400, detail=f"custom_mechanics.{title}: пустой текст правила")
            if len(rule) > MAX_RULE_CHARS:
                raise HTTPException(
                    status_code=400,
                    detail=f"custom_mechanics.{title}: текст длиннее {MAX_RULE_CHARS} символов",
                )
            mech_severity = str(item.get("severity") or "critical").strip().lower()
            if mech_severity not in SEVERITIES:
                raise HTTPException(
                    status_code=400,
                    detail=f"custom_mechanics.{title}: допустимо {', '.join(SEVERITIES)}",
                )
            mech_id = str(item.get("id") or "").strip().lower()
            threshold = item.get("threshold", 80)
            import math

            if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold) or not 0 <= threshold <= 100:
                raise HTTPException(status_code=400, detail=f"custom_mechanics.{title}.threshold: нужно число 0..100")
            entry = {"title": title[:120], "rule": rule, "severity": mech_severity, "threshold": threshold}
            if mech_id:
                entry["id"] = mech_id
            else:
                entry["id"] = f"custom_{index}"
            custom.append(entry)
        patch["custom_mechanics"] = custom
    if not patch:
        raise HTTPException(status_code=400, detail="пустые настройки проверки")
    return patch


@router.get("/{project_id}/node-check/{scope}/settings")
async def node_check_settings_get(
    project_id: int,
    scope: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Настройки проверки ноды с дефолтами: режим, автопроверка, циклы, агент."""
    from app.services.node_sheet_check import get_settings, list_agents

    name = _node_check_scope_or_400(scope)
    p = _project_or_404(await session.get(Project, project_id))
    return {"scope": name, "settings": get_settings(p, name), "agents": list_agents(name)}


@router.post("/{project_id}/node-check/{scope}/settings")
async def node_check_settings_set(
    project_id: int,
    scope: str,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сохранить настройки проверки: кривые значения → 400, иначе — итог."""
    from app.services.node_sheet_check import write_settings

    name = _node_check_scope_or_400(scope)
    p = _project_or_404(await session.get(Project, project_id))
    patch = _node_check_settings_patch(body, name)
    settings = write_settings(p, name, patch)
    await commit_with_retry(session)
    return {"scope": name, "settings": settings}


@router.get("/{project_id}/node-check/{scope}/mechanics")
async def node_check_mechanics(
    project_id: int,
    scope: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Механики ноды списком: id, название, пояснение и включена ли сейчас."""
    from app.services.node_sheet_check import get_settings, mechanics_for

    name = _node_check_scope_or_400(scope)
    p = _project_or_404(await session.get(Project, project_id))
    return {"scope": name, "mechanics": mechanics_for(name, get_settings(p, name))}


@router.get("/{project_id}/node-check/{scope}/prompt")
async def node_check_prompt_get(
    project_id: int,
    scope: str,
    agent: str = "default",
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Правила проверки: рендер (что видит модель) + шаблон с {{MECHANICS}} для правки."""
    from app.services.node_sheet_check import apply_mechanics, get_settings, read_agent_prompt

    name = _node_check_scope_or_400(scope)
    project = _project_or_404(await session.get(Project, project_id))
    try:
        template = read_agent_prompt(name, agent)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    rendered = apply_mechanics(template, name, get_settings(project, name))
    return {"scope": name, "agent": agent, "text": rendered, "template": template}


@router.post("/{project_id}/node-check/{scope}/prompt")
async def node_check_prompt_set(
    project_id: int,
    scope: str,
    body: dict = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сохранить отредактированные правила проверки."""
    from app.services.node_sheet_check import save_agent_prompt

    name = _node_check_scope_or_400(scope)
    _project_or_404(await session.get(Project, project_id))
    agent = str(body.get("agent") or "default").strip() or "default"
    text = str(body.get("text") or "")
    try:
        return save_agent_prompt(name, agent, text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class NodeCheckSelectBody(BaseModel):
    unit_key: str
    variant_id: str
    approve: bool


@router.post("/{project_id}/node-check/{scope}/select")
async def node_check_select(
    project_id: int,
    scope: str,
    body: NodeCheckSelectBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.node_check_variants import select_variant

    name = _node_check_scope_or_400(scope)
    project = _project_or_404(await session.get(Project, project_id))
    try:
        result = await select_variant(session, project, name, body.unit_key, body.variant_id, body.approve)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await commit_with_retry(session)
    await publish_project_event(project_id, event_type="project_updated", payload={"node_check_selected": body.unit_key})
    return result


class ImageHistorySelectBody(BaseModel):
    scope: str
    unit_key: str
    image_sha256: str | None = None
    path: str | None = None


@router.post("/{project_id}/image-history/select")
async def image_history_select(
    project_id: int,
    body: ImageHistorySelectBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сделать выбранную прошлую картинку текущей (промт и описание не трогаем)."""
    from app.services.image_history import scope_for_unit, unit_lock
    from app.services.image_history_restore import restore_version

    name = _node_check_scope_or_400(body.scope)
    p = _project_or_404(await session.get(Project, project_id))
    unit_key = (body.unit_key or "").strip()
    if scope_for_unit(unit_key) != name:
        raise HTTPException(status_code=400, detail="unit_key не относится к выбранной ноде")
    if not body.image_sha256 and not body.path:
        raise HTTPException(status_code=400, detail="не указана выбранная версия")
    try:
        async with unit_lock(p.id, name, unit_key):
            result = await restore_version(
                session, p, name, unit_key, body.image_sha256, body.path
            )
            await commit_with_retry(session)
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"image_history_restored": unit_key, "file": result.get("path")},
    )
    return result


@router.post("/{project_id}/node-check/{scope}/apply")
async def node_check_apply(
    project_id: int,
    scope: str,
    body: NodeCheckApplyBody = Body(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Применить вердикт: перерисовать одну единицу (новым промтом, если он есть).

    Единицу проверяем по тем же данным, что отдаёт панель проверки: нет такого
    ключа в ноде — 404, неизвестная нода — 400. Генерация синхронная: ручной
    разбор ждёт картинку, а не «запущено когда-нибудь».
    """
    from app.services.node_check_regen import regen_unit
    from app.services.node_sheet_check import SCOPES, list_units

    name = (scope or "").strip().lower()
    if name not in SCOPES:
        raise HTTPException(
            status_code=400,
            detail=f"нет проверки для ноды «{scope}» (есть: {', '.join(SCOPES)})",
        )
    p = _project_or_404(await session.get(Project, project_id))
    unit_key = (body.unit_key or "").strip()
    if not unit_key:
        raise HTTPException(status_code=400, detail="unit_key пуст")
    units = await list_units(session, p, name)
    if unit_key not in {unit.key for unit in units}:
        raise HTTPException(status_code=404, detail=f"единица «{unit_key}» не найдена в ноде {name}")
    # Проверка прочитана — отпускаем текущую транзакцию: регенерация пишет своей
    # сессией и ходит в провайдера минутами, держать ради этого читателя незачем.
    # id берём до rollback: после него ORM-объект истёк и p.id уже не прочитать.
    pid = p.id
    await session.rollback()
    try:
        path = await regen_unit(pid, name, unit_key, body.regen_prompt)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await publish_project_event(
        pid,
        event_type="project_updated",
        payload={"node_check_regen": unit_key, "file": str(path)},
    )
    from app.services.node_sheet_check import notify_new_image

    notify_new_image(pid, name, unit_key)
    return {"started": True, "unit_key": unit_key, "file": str(path)}


#: Каким артефактом живёт каждая нода проверки: по нему собирается история версий.
_NODE_CHECK_HISTORY_KINDS = {
    "locations": "location_reference",
    "heroes": "hero_reference",
    "items": "item_reference",
    "backgrounds": "background_reference",
    "frames": "scene_image",
}


@router.get("/{project_id}/node-check/{scope}/history")
async def node_check_history(
    project_id: int,
    scope: str,
    unit_key: str = Query("", description="Фильтр по единице: loc:f16, hero:c03, bg:f22"),
    limit: int = Query(300, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """История референсов ноды: все версии картинок из артефактов, свежие сверху.

    Панель проверки показывает вердикт, а тут — что вообще рисовалось: каждая
    перерисовка (в том числе перегенерация по промту проверки) оставляет
    артефакт. Отдаём прямые ссылки на просмотр и на скачивание.
    """
    from sqlalchemy import select

    from app.models import Artifact
    from app.services.image_history import (
        artifact_unit_key,
        scan_archived,
        source_from_artifact_meta,
        upload_fields_from_meta,
    )
    from app.services.node_check_variants import sha256
    from app.services.node_sheet_check import _artifact_meta, read_scope_state

    name = _node_check_scope_or_400(scope)
    kind = _NODE_CHECK_HISTORY_KINDS[name]
    p = _project_or_404(await session.get(Project, project_id))
    state = read_scope_state(p, name)
    rows = (
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.project_id == project_id, Artifact.kind == kind)
                .order_by(Artifact.id.desc())
            )
        )
        .scalars()
        .all()
    )

    active_paths: dict[str, str] = {}
    active_shas: dict[str, str] = {}
    active_artifacts: dict[str, Artifact] = {}
    for art in rows:
        meta = _artifact_meta(art)
        key = artifact_unit_key(name, meta, art.path)
        if not key:
            continue
        if key not in active_artifacts:
            active_artifacts[key] = art
            if art.path:
                active_paths[key] = str(Path(art.path).resolve())
            file = Path(str(art.path or ""))
            if file.is_file():
                active_shas[key] = sha256(file)
            elif meta.get("image_sha256"):
                active_shas[key] = str(meta["image_sha256"])
    if name == "locations":
        for code, info in ((p.meta or {}).get("published_location_references") or {}).items():
            if not isinstance(info, dict) or not info.get("path"):
                continue
            key = f"loc:{code}"
            active_paths[key] = str(Path(str(info["path"])).resolve())
            if info.get("sha256"):
                active_shas[key] = str(info["sha256"])

    items: list[dict] = []
    seen_files: set[str] = set()
    seen_sha: set[str] = set()

    def verdict_for(key: str, digest: str | None) -> dict:
        if not digest:
            return {}
        unit_state = (state["units"].get(key) or {}) if isinstance(state, dict) else {}
        return next(
            (v for v in unit_state.get("variants") or [] if v.get("image_sha256") == digest),
            {},
        )

    def add_entry(
        key: str,
        resolved: str,
        digest: str,
        *,
        created_at: Any,
        prompt: str,
        meta: dict,
        active: bool,
        archived: bool,
        source: str,
        extra: dict | None = None,
    ) -> None:
        file = Path(resolved)
        verdict = verdict_for(key, digest)
        code = key.split(":", 1)[-1]
        item = {
            "unit_key": key,
            "code": code,
            "kind": kind,
            "path": resolved,
            "url": f"/api/files?path={quote(resolved)}&thumb=1",
            "full_url": f"/api/files?path={quote(resolved)}",
            "download_url": f"/api/files?path={quote(resolved)}&download=1",
            "created_at": created_at,
            "size": file.stat().st_size,
            "exists": True,
            "prompt_chars": len(prompt),
            "prompt": prompt[:600],
            "verdict": verdict.get("verdict") or None,
            "score": verdict.get("score"),
            "score_percent": verdict.get("score_percent"),
            "mechanic_scores": verdict.get("mechanic_scores") or [],
            "checked_at": verdict.get("checked_at") or None,
            "image_sha256": digest,
            "active": active,
            "archived": archived,
            "source": source,
            "upload": upload_fields_from_meta(meta),
            "selectable": True,
        }
        if extra:
            item.update(extra)
        items.append(item)

    for art in rows:
        meta = _artifact_meta(art)
        key = artifact_unit_key(name, meta, art.path)
        if not key or (unit_key and key != unit_key):
            continue
        raw_path = str(art.path or "").strip()
        if not raw_path:
            continue
        resolved = str(Path(raw_path).resolve())
        file = Path(resolved)
        if not file.is_file() or resolved in seen_files:
            continue
        digest = sha256(file)
        # Разные файлы одного артефактного списка — разные версии, даже если
        # байты совпали. Дедуп по SHA нужен только для наложения общей истории
        # и legacy-папок на уже показанные артефакты.
        seen_files.add(resolved)
        seen_sha.add(digest)
        add_entry(
            key,
            resolved,
            digest,
            created_at=art.created_at.isoformat() if art.created_at else None,
            prompt=str(meta.get("prompt") or meta.get("hero_prompt") or ""),
            meta=meta,
            active=resolved == active_paths.get(key) or digest == active_shas.get(key),
            archived=bool(meta.get("archived")),
            source=source_from_artifact_meta(meta),
            extra={"artifact_id": art.id, "original_path": resolved},
        )

    for entry in scan_archived(p, name, unit_key or None):
        key = str(entry.get("unit_key") or "")
        if not key or (unit_key and key != unit_key):
            continue
        resolved = str(Path(entry["path"]).resolve())
        if not Path(resolved).is_file() or resolved in seen_files:
            continue
        digest = str(entry.get("sha256") or "")
        if not digest or digest in seen_sha:
            continue
        seen_files.add(resolved)
        seen_sha.add(digest)
        sidecar = entry.get("meta") or {}
        artifact_meta = sidecar.get("artifact_meta") or {}
        add_entry(
            key,
            resolved,
            digest,
            created_at=sidecar.get("created_at"),
            prompt=str(
                artifact_meta.get("prompt")
                or artifact_meta.get("hero_prompt")
                or sidecar.get("prompt")
                or ""
            ),
            meta=sidecar,
            active=resolved == active_paths.get(key) or digest == active_shas.get(key),
            archived=True,
            source=source_from_artifact_meta(sidecar),
            extra={
                "archived_reason": sidecar.get("archived_reason"),
                "original_path": sidecar.get("original_path"),
                "history_path": resolved,
                "artifact_id": sidecar.get("artifact_id"),
            },
        )

    # Старые версии: фон и персонаж исторически рисовались в один файл, прежние
    # картинки лежали в <каталог>/history. Показываем и их, пока они не в архиве.
    import json
    import re

    archive_dirs: set[Path] = set()
    for art in rows:
        if art.path:
            archive_dirs.add(Path(str(art.path)).parent / "history")
    prefix = {"locations": "loc", "heroes": "hero", "items": "item", "backgrounds": "bg", "frames": "frame"}[name]
    for directory in sorted(archive_dirs):
        if not directory.is_dir():
            continue
        for file in sorted(directory.glob("*.png")):
            match = re.match(r"^(?P<code>.+?)-\d{8}-\d{6}", file.name)
            code = match.group("code") if match else file.stem
            key = f"{prefix}:{code}"
            if unit_key and key != unit_key:
                continue
            resolved = str(file.resolve())
            if resolved in seen_files:
                continue
            digest = sha256(file)
            if digest in seen_sha:
                continue
            seen_files.add(resolved)
            seen_sha.add(digest)
            prompt = ""
            sidecar = file.with_suffix(".json")
            if sidecar.is_file():
                try:
                    prompt = str((json.loads(sidecar.read_text(encoding="utf-8")) or {}).get("prompt") or "")
                except (OSError, ValueError):
                    prompt = ""
            add_entry(
                key,
                resolved,
                digest,
                created_at=None,
                prompt=prompt,
                meta={"prompt": prompt},
                active=False,
                archived=True,
                source="legacy",
                extra={"history_path": resolved},
            )

    for key, unit_state in state["units"].items():
        if unit_key and key != unit_key:
            continue
        for variant in unit_state.get("variants") or []:
            raw_path = str(variant.get("path") or "").strip()
            if not raw_path:
                continue
            resolved = str(Path(raw_path).resolve())
            file = Path(resolved)
            if not file.is_file() or resolved in seen_files:
                continue
            digest = sha256(file)
            if digest in seen_sha:
                continue
            seen_files.add(resolved)
            seen_sha.add(digest)
            add_entry(
                key,
                resolved,
                digest,
                created_at=variant.get("checked_at"),
                prompt="",
                meta=variant.get("artifact_meta") or {},
                active=False,
                archived=True,
                source="node_check",
                extra={
                    "variant_id": variant["id"],
                    "history_path": resolved,
                },
            )

    items.sort(key=lambda row: row.get("created_at") or "", reverse=True)
    items.sort(key=lambda row: 0 if row.get("active") else 1)
    page = items[offset : offset + limit]
    return {
        "scope": name,
        "unit_key": unit_key,
        "total": len(items),
        "offset": offset,
        "limit": limit,
        "items": page,
    }


@router.post("/{project_id}/remount-video")
async def remount_project_video(
    project_id: int,
    audio_only: bool = Query(False),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Перемонтаж: синхрон xlsx→кадры, Whisper по озвучке, новая сборка (видеоклипы не трогаем)."""
    from app.services.remount_video import remount_video

    p = _project_or_404(await session.get(Project, project_id))
    result = await remount_video(session, p, run_assemble=not audio_only)
    await commit_with_retry(session)
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={
            "remount_video": True,
            "done": result.get("done"),
            "error": result.get("error"),
            "final_video": result.get("final_video"),
        },
    )
    if result.get("error") and not result.get("done"):
        raise HTTPException(status_code=400, detail=result)
    return result


@router.post("/restore-original-voiceover")
async def restore_all_parents_voiceover(
    dry_run: bool = Query(False),
    force: bool = Query(False),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Восстановить исходный voiceover у всех родительских проектов."""
    from app.services.voiceover_recovery import restore_all_parent_voiceovers

    summary = await restore_all_parent_voiceovers(session, dry_run=dry_run, force=force)
    if summary.get("restored"):
        for row in summary.get("results", []):
            if row.get("restored"):
                await publish_project_event(
                    int(row["project_id"]),
                    event_type="project_updated",
                    payload={"voiceover_restored": True, "source": row.get("source")},
                )
    return summary


@router.post("/{project_id}/restore-original-voiceover")
async def restore_project_voiceover(
    project_id: int,
    dry_run: bool = Query(False),
    force: bool = Query(False),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Восстановить исходный voiceover одного проекта."""
    from app.services.mass_factory import mass_parent_id
    from app.services.voiceover_recovery import is_parent_project, restore_original_voiceover

    p = _project_or_404(await session.get(Project, project_id))
    if not is_parent_project(p):
        raise HTTPException(
            status_code=400,
            detail={
                "reason": "child_project_skipped",
                "mass_parent_id": mass_parent_id(p),
                "hint": "восстановление только для родительских проектов",
            },
        )
    result = await restore_original_voiceover(session, p, dry_run=dry_run, force=force)
    if result.get("restored"):
        await commit_with_retry(session)
        await publish_project_event(
            project_id,
            event_type="project_updated",
            payload={"voiceover_restored": True, "source": result.get("source")},
        )
    return result


@router.get("/{project_id}/original-voiceover-preview")
async def preview_original_voiceover(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Показать, откуда будет взят исходный voiceover (без записи)."""
    from app.services.voiceover_recovery import find_original_voiceover, is_parent_project

    p = _project_or_404(await session.get(Project, project_id))
    if not is_parent_project(p):
        raise HTTPException(
            status_code=400,
            detail="preview только для родительских проектов",
        )
    cand = await find_original_voiceover(session, p)
    if cand is None:
        return {
            "project_id": project_id,
            "found": False,
            "preview": None,
            "source": None,
            "chars": 0,
        }
    return {
        "project_id": project_id,
        "found": True,
        "source": cand.source,
        "chars": len(cand.text),
        "preview": cand.text[:500],
    }


@router.get("/{project_id}/harness/status")
async def harness_status(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Агентский снимок ops_telemetry + хвост events.jsonl."""
    from app.services.agent_harness import harness_status_payload

    p = _project_or_404(await session.get(Project, project_id))
    return harness_status_payload(p)


@router.post("/{project_id}/harness/verify")
async def harness_verify(
    project_id: int,
    allow_repair: bool = Query(False),
    include_http: bool = Query(True),
    action_operator: str | None = Header(default=None, alias="X-Action-Layer-Operator"),
    action_plan: str | None = Header(default=None, alias="X-Action-Layer-Plan"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Проверить disk/R48/node_runs + HTTP artifacts/assets/xlsx; опц. soft-start одного шага."""
    from app.services.action_layer.chat_caller import is_chat_caller
    from app.services.agent_harness import HARNESS_FORBIDDEN_STEPS, run_harness_verify

    p = _project_or_404(await session.get(Project, project_id))
    if allow_repair:
        # Extra guard: never repair forbidden via query tricks inside service
        pass
    report = await run_harness_verify(
        session,
        p,
        allow_repair=allow_repair,
        include_http=include_http,
        # Починку запросил человек — номер очереди чата переходит к нему; задача чата — нет.
        keep_chat_owner=await is_chat_caller(action_operator, action_plan),
    )
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="harness_verify",
        payload={"ok": report.ok, "next_action": report.next_action},
    )
    out = report.to_dict()
    out["forbidden_steps"] = sorted(HARNESS_FORBIDDEN_STEPS)
    return out


@router.post("/{project_id}/node-bg")
async def upload_node_background(
    project_id: int,
    node_key: str = Query(..., min_length=1),
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Загрузить кастомный фон для карточки ноды на канвасе."""
    import re
    from urllib.parse import quote

    p = _project_or_404(await session.get(Project, project_id))
    safe_key = re.sub(r"[^a-zA-Z0-9_\-]", "_", node_key.strip())
    suffix = Path(file.filename or "bg.png").suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        suffix = ".png"

    bg_dir = Path(p.data_dir) / "node_backgrounds"
    bg_dir.mkdir(parents=True, exist_ok=True)
    target = bg_dir / f"{safe_key}{suffix}"

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="пустой файл")
    target.write_bytes(content)

    if settings.s3_configured:
        try:
            import json
            import mimetypes

            from app.services.storage import get_storage, tenant_key

            mime = mimetypes.guess_type(target.name)[0] or "image/png"
            storage = get_storage()
            key = tenant_key(p.tenant_id, f"projects/{project_id}/node_backgrounds/{target.name}")
            await storage.put_file(key, target, content_type=mime)
            sidecar = target.with_suffix(".json")
            sidecar.write_text(json.dumps({"storage_key": key, "mime": mime}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            logger.warning("хранилище: сбой загрузки фона ноды {} в S3", target.name, exc_info=True)

    preview_url = f"/api/files?path={quote(str(target.resolve()))}"
    return {"ok": True, "preview_url": preview_url}


@router.get("/{project_id}/backgrounds/{code}/views/{view_id}/prompt")
async def preview_single_background_view_prompt(
    project_id: int,
    code: str,
    view_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Preview the selected view contract, including material/light instructions."""
    from app.services.plan_cinema import apply as plan_apply
    from app.services.plan_cinema.background_reference import single_view_prompt

    p = _project_or_404(await session.get(Project, project_id))
    attrs = (await plan_apply.load_backgrounds(session, p)).get(code)
    if not attrs:
        raise HTTPException(status_code=404, detail="Локация не найдена")
    try:
        return single_view_prompt(p, attrs, view_id, require_reference_ready=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc



@router.post("/{project_id}/backgrounds/{code}/views/{view_id}/regenerate")
async def generate_single_background_view(
    project_id: int,
    code: str,
    view_id: str,
    body: RegenerateWithPromptBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Нарисовать одиночный вид фона; новый промт — в принятый вид карточки.

    ``single_view_prompt`` собирает финальный текст из ``виды[view_id]["промт"]``
    плюс инструкция по референсу и STYLE-блок. Поэтому новый промт кладём
    ровно туда: следующая генерация (и ручная, и из проверки) возьмёт его.
    """
    from sqlalchemy.orm.attributes import flag_modified

    from app.models import Entity
    from app.services.plan_cinema import apply as plan_apply
    from app.services.plan_cinema.background_reference import single_view_prompt
    from app.services.plan_cinema.backgrounds_render import background_path, record_artifact, render_one

    p = _project_or_404(await session.get(Project, project_id))
    regen_prompt = (body.prompt or "").strip() if body else ""
    if regen_prompt:
        entity = (
            (
                await session.execute(
                    select(Entity).where(
                        Entity.project_id == p.id,
                        Entity.type == "background",
                        Entity.code == code,
                    )
                )
            )
            .scalars()
            .first()
        )
        if entity is None:
            raise HTTPException(status_code=404, detail="нет принятой локации")
        attrs_entity = dict(entity.attrs or {})
        views = [dict(view) if isinstance(view, dict) else view for view in attrs_entity.get("виды") or []]
        hit = next((view for view in views if isinstance(view, dict) and view.get("id") == view_id), None)
        if hit is None:
            raise HTTPException(status_code=404, detail=f"вида {view_id} нет в карточке локации")
        hit["промт"] = regen_prompt
        attrs_entity["виды"] = views
        entity.attrs = attrs_entity
        flag_modified(entity, "attrs")
        await commit_with_retry(session)
        logger.info(
            "[#{}] фон {} вид {}: новый промт из проверки ({} симв)",
            p.id,
            code,
            view_id,
            len(regen_prompt),
        )
    rows = await plan_apply.load_backgrounds(session, p)
    attrs = dict(rows.get(code) or {})
    if not attrs or attrs.get("background_plan_version") != 2:
        raise HTTPException(status_code=404, detail="нет принятой локации")
    try:
        info = single_view_prompt(p, attrs, view_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    output_code = f"{code}-{view_id}"
    path = background_path(p, output_code)
    if path.exists():
        raise HTTPException(status_code=409, detail="одиночный вид уже существует; не перезаписываю автоматически")
    made = await render_one(session, p, code=output_code, prompt=info["prompt"],
                            style=info["style"], force=False, preserve_prompt=True,
                            layout_reference=info["layout_reference"])
    if made is None:
        raise HTTPException(status_code=502, detail="не получена картинка одиночного вида")
    await record_artifact(session, p, code=output_code, path=made, extra={
        "location_code": code, "view_id": view_id, "source_key": attrs.get("source_key"),
        "render_contract": "single_view_with_location_reference"})
    await commit_with_retry(session)
    await publish_project_event(p.id, event_type="project_updated", payload={"background_view": output_code})
    return {"ok": True, "code": output_code, "file_path": str(made),
            "preview_url": f"/api/files?path={made}", "final_prompt": info["prompt"],
            "view_prompt": info["view_prompt"], "layout_reference": info["layout_reference"]}



@router.post("/{project_id}/backgrounds/{code}/topdown")
async def generate_background_topdown(
    project_id: int,
    code: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.services.plan_cinema import apply as plan_apply
    from app.services.plan_cinema.background_reference import reference_info
    from app.services.plan_cinema.background_sheets import expand_sheets

    p = _project_or_404(await session.get(Project, project_id))
    rows = expand_sheets(await plan_apply.load_backgrounds(session, p))
    attrs = dict(rows.get(code) or {})
    if not attrs or attrs.get("background_sheet_version") != 1:
        raise HTTPException(status_code=404, detail="нет принятой локации для образца сверху")
    info = reference_info(p, attrs)
    if not info.get("ready"):
        raise HTTPException(status_code=409, detail="Локация ещё не создана: запусти отдельную ноду «Локации»")
    return {"ok": True, "layout_reference": info,
            "preview_url": f"/api/files?path={info['path']}"}
