"""REST: /api/projects."""

import asyncio
import re
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, status
from loguru import logger
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from app.db import commit_with_retry
from app.models import ArtifactKind, BatchProject, Frame, Project, ProjectStatus
from app.services.default_project import default_auto_mode_for_new_project
from app.services.event_bus import publish_project_event
from app.services.mass_factory import mass_parent_id
from app.services.project_state import recompute_status
from app.services.project_steps import list_step_codes, start_step
from app.services.run_sync import _get_default_workflow_id, ensure_run_for_project, sync_run_for_project
from app.services.sidebar_layout import (
    ensure_project_layout,
    get_gen_queue,
    layout_for_api,
    remove_project_from_layout,
)
from app.services.sidebar_layout import (
    sync_projects as sync_sidebar_projects,
)
from app.storage import ProjectSheet
from app.web.deps import get_session
from app.web.project_dto import project_to_detail, project_to_summary
from app.web.schemas import CreateProjectRequest, ProjectDetail, ProjectSummary, WorkflowRunDetail

router = APIRouter(prefix="/projects", tags=["projects"])


def _slugify(s: str) -> str:
    """Простой кириллица-латиница slugifier (как в app/services)."""
    base = re.sub(r"[^\w\s-]", "", s.lower(), flags=re.UNICODE).strip()
    base = re.sub(r"[\s_-]+", "-", base, flags=re.UNICODE)
    # Транслит кириллицы — повторяем существующую логику из проекта.
    cyr = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
    lat = [
        "a",
        "b",
        "v",
        "g",
        "d",
        "e",
        "yo",
        "zh",
        "z",
        "i",
        "y",
        "k",
        "l",
        "m",
        "n",
        "o",
        "p",
        "r",
        "s",
        "t",
        "u",
        "f",
        "h",
        "c",
        "ch",
        "sh",
        "sch",
        "",
        "y",
        "",
        "e",
        "yu",
        "ya",
    ]
    table = dict(zip(cyr, lat, strict=False))
    out_chars: list[str] = []
    for ch in base:
        out_chars.append(table.get(ch, ch))
    base = "".join(out_chars)
    base = re.sub(r"[^a-z0-9-]", "", base)
    base = re.sub(r"-+", "-", base).strip("-")
    if not base:
        base = "project"
    return base[:80]


@router.get("", response_model=list[ProjectSummary])
async def list_projects(
    session: AsyncSession = Depends(get_session),
    pipeline_mode: str | None = Query(default=None),
    mine_only: bool = Query(default=False),
) -> list[ProjectSummary]:
    """Лёгкий список для сайдбара: без recompute/disk-recover.

    Раньше на каждый poll (5с) гоняли ``recompute_status`` по всем root —
    внутри ``recover_*_from_disk`` + куча COUNT. При живой генерации это
    давало 6–14с на ``GET /api/projects`` и сайдбар «висел».
    Статус в списке = то, что уже в БД; тяжёлый recompute остаётся в
    ``GET /projects/{id}`` и воркере.

    ``pipeline_mode`` — изоляция механик: проекты чужой механики не
    отдаются вовсе (НЕ скрываются фронтом, а отрезаются запросом).
    """
    if pipeline_mode is not None:
        mode = pipeline_mode.strip().lower()
        if mode not in ("v1", "v2"):
            raise HTTPException(status_code=400, detail="pipeline_mode must be 'v1' or 'v2'")
    else:
        mode = None
    query = select(Project)
    if mode is not None:
        query = query.where(Project.pipeline_mode == mode)
    if mine_only:
        from app.services.studio_auth import current_identity

        identity = current_identity()
        if identity and identity.is_admin:
            tid = identity.tenant_id
            if tid:
                query = query.where(or_(Project.tenant_id == tid, Project.tenant_id.is_(None)))
            else:
                query = query.where(Project.tenant_id.is_(None))
    rows = (
        (
            await session.execute(
                query.options(
                    defer(Project.general_plan),
                    defer(Project.script_text),
                    defer(Project.hero_description),
                    defer(Project.hero_descriptions),
                    defer(Project.hero_variations),
                    defer(Project.hero_variation_modifiers),
                    defer(Project.item_descriptions),
                    defer(Project.item_variations),
                    defer(Project.prompt_overrides),
                    defer(Project.gpt_text_overrides),
                ).order_by(Project.id.desc())
            )
        )
        .scalars()
        .all()
    )
    root_ids = {p.id for p in rows if mass_parent_id(p) is None and p.batch_id is None}
    batch_subprojects: dict[int, tuple[int, int]] = {}
    batch_names: dict[int, str] = {}
    batch_rows = (await session.execute(select(BatchProject))).scalars().all()
    for b in batch_rows:
        batch_names[b.id] = b.name
    for p in rows:
        if p.batch_id is not None and p.batch_position is not None:
            batch_subprojects[p.id] = (p.batch_id, int(p.batch_position))
    sync_sidebar_projects(
        root_ids,
        batch_subprojects=batch_subprojects,
        batch_names=batch_names,
    )
    sidebar_project_ids = root_ids | set(batch_subprojects.keys())
    layout = layout_for_api(sidebar_project_ids)
    placements = layout.get("project_layout") or {}
    # Позиции очереди — по полной gen_queue (включая дочерние mass/manual).
    # layout_for_api(sidebar_project_ids) выкидывает children из queue_map,
    # из‑за этого круг в сайдбаре оставался без цифры при живом toast.
    # Файл очереди общий для студии: место считается среди своих проектов
    # арендатора (как в GET /sidebar-layout), иначе номер выдавал бы чужие.
    from app.services.gen_queue import own_gen_queue

    queue_pos = {pid: idx + 1 for idx, pid in enumerate(await own_gen_queue(session, get_gen_queue()))}
    out: list[ProjectSummary] = []
    for p in rows:
        qpos = queue_pos.get(p.id)
        if mass_parent_id(p) is not None:
            out.append(project_to_summary(p, gen_queue_position=qpos))
            continue
        pl = placements.get(str(p.id)) or {}
        try:
            order = int(pl["order"])
        except (KeyError, TypeError, ValueError):
            order = None
        fid = pl.get("folder_id")
        out.append(
            project_to_summary(
                p,
                sidebar_folder_id=str(fid) if fid else None,
                sidebar_order=order,
                gen_queue_position=qpos,
            )
        )
    return out


@router.get("/steps/catalog")
async def steps_catalog() -> list[dict[str, str]]:
    """Каталог шагов пайплайна (для веб-UI без Telegram)."""
    return list_step_codes()


@router.get("/{project_id}/shots-report")
async def project_shots_report(project_id: int, session: AsyncSession = Depends(get_session)):
    """HTML ноды fw_report. GET только отдаёт файл, кадры не пересчитывает."""
    from fastapi.responses import HTMLResponse

    from app.services.shots_report import existing_shots_report_path

    p = await session.get(Project, project_id)
    if p is None:
        raise HTTPException(status_code=404, detail="project not found")
    existing = existing_shots_report_path(p)
    if existing is None:
        raise HTTPException(
            status_code=404,
            detail="отчёт пишет нода fw_report — сначала прогон группы script_frames_qc",
        )
    return HTMLResponse(existing.read_text(encoding="utf-8"))


@router.get("/{project_id}", response_model=ProjectDetail)
async def get_project(project_id: int, session: AsyncSession = Depends(get_session)) -> ProjectDetail:
    p = await session.get(Project, project_id)
    if p is None:
        raise HTTPException(status_code=404, detail="project not found")
    # Свежий meta (user_stop) — иначе stale recompute затирает ⏹ и снова крутит ноду.
    await session.refresh(p)
    from app.services.node_groups import (
        script_frames_qc_needs_upgrade,
        upgrade_script_frames_qc_on_project,
    )

    # Upgrade только если нужен: иначе poll GET со старым snapshot затирает
    # ▶ (enriching_* + active_excel_gpt_node_key) и нода висит в «ожидании».
    meta_now = p.meta if isinstance(p.meta, dict) else {}
    if script_frames_qc_needs_upgrade(meta_now) and await upgrade_script_frames_qc_on_project(session, p):
        await commit_with_retry(session)
        await session.refresh(p)
    await recompute_status(session, p, log_prefix="recompute(web_get)")
    await commit_with_retry(session)
    await session.refresh(p)
    return project_to_detail(p)


@router.post("", response_model=ProjectDetail, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: Annotated[CreateProjectRequest, Body()],
    session: AsyncSession = Depends(get_session),
) -> ProjectDetail:
    if not body.title or not body.title.strip():
        raise HTTPException(status_code=400, detail="title is required")

    # Проверяем стартовую группу до создания проекта: несовместимость — 409,
    # неизвестная группа — 400; иначе не останется проект-сирота.
    start_group = None
    if body.start_group_id:
        from app.services.node_groups import (
            GroupPipelineModeError,
            get_node_group,
            group_matches_pipeline_mode,
        )

        start_group = get_node_group(body.start_group_id)
        if start_group is None:
            raise HTTPException(status_code=400, detail=f"неизвестная группа {body.start_group_id!r}")
        if not group_matches_pipeline_mode(start_group.pipeline_mode, body.pipeline_mode):
            raise HTTPException(
                status_code=409,
                detail=str(GroupPipelineModeError(start_group, body.pipeline_mode)),
            )

    display_title = body.title.strip()
    base_slug = _slugify(display_title)
    # Уникализируем slug.
    slug = base_slug
    suffix = 2
    while (
        await session.execute(select(Project).where(Project.slug == slug))
    ).scalar_one_or_none() is not None:
        slug = f"{base_slug}-{suffix}"
        suffix += 1
    auto_mode = body.auto_mode
    if not body.auto_mode and default_auto_mode_for_new_project():
        auto_mode = True
    p = Project(
        slug=slug,
        title=display_title,
        topic=(body.topic.strip() if body.topic and body.topic.strip() else ""),
        hero_mode=body.hero_mode,
        status=ProjectStatus.new,
        auto_mode=auto_mode,
        pipeline_mode=body.pipeline_mode,
        meta={},
    )
    session.add(p)
    await session.flush()
    if auto_mode:
        from app.services.project_control import arm_auto_await_manual_start

        arm_auto_await_manual_start(p)
    ensure_project_layout(p.id, folder_id=body.sidebar_folder_id)
    sheet = ProjectSheet(file_path=p.data_dir / "project.xlsx")
    sheet.ensure_initialized(project_id=p.id, slug=p.slug)
    sheet.write_general(
        topic=p.topic,
        slug=p.slug,
        hero_mode=p.hero_mode,
        status=p.status.value,
    )
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(
        p.id,
        event_type="project_created",
        payload={
            "slug": p.slug,
            "title": p.title,
            "topic": p.topic,
        },
    )
    wf_id = await _get_default_workflow_id()
    if wf_id is not None:
        try:
            await ensure_run_for_project(p.id, wf_id)
            await sync_run_for_project(p.id)
        except Exception:
            pass
    if start_group is not None:
        from app.services.node_groups import GroupPipelineModeError, insert_node_group

        try:
            await insert_node_group(session, p, start_group.group_id)
        except GroupPipelineModeError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        await session.refresh(p)
    await recompute_status(session, p, log_prefix="recompute(create)")
    await commit_with_retry(session)
    await session.refresh(p)
    return project_to_detail(p)


@router.post("/{project_id}/child", response_model=ProjectDetail, status_code=status.HTTP_201_CREATED)
async def create_child_project(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> ProjectDetail:
    """Дочерний проект: настройки/промты/gpt_text родителя; без VO/Excel/результатов."""
    from loguru import logger

    from app.services.project_child import (
        create_child_from_parent,
        finalize_child_data_dir,
    )

    parent = await session.get(Project, project_id)
    if parent is None:
        raise HTTPException(status_code=404, detail="project not found")

    try:
        child = await create_child_from_parent(session, parent, slugify=_slugify)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # Сначала короткий commit — не держим write-lock на время copytree.
    await commit_with_retry(session)
    await session.refresh(child)
    try:
        await finalize_child_data_dir(parent, child)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "create_child #{}: data_dir copy failed after commit: {}",
            child.id,
            exc,
        )
    # sync нод в фоне — иначе HTTP ждёт busy_timeout SQLite под нагрузкой воркера.
    asyncio.create_task(sync_run_for_project(child.id))
    await publish_project_event(
        child.id,
        event_type="project_created",
        payload={"slug": child.slug, "title": child.title, "topic": child.topic, "parent_id": project_id},
    )
    return project_to_detail(child)


@router.get("/{project_id}/run", response_model=WorkflowRunDetail)
async def get_project_run(project_id: int, session: AsyncSession = Depends(get_session)):
    """Прогон канваса проекта с node_runs (его читает чат: статусы нод, ошибки, окна трат).

    Перенос из video-pipeline int/chat-v1 без project.db: одна база, снимок
    прогона догоняет холст через ``sync_run_snapshot_from_canvas_graph``.
    """
    from app.models import WorkflowRun
    from app.services.canvas_graph import sync_run_snapshot_from_canvas_graph

    p = await session.get(Project, project_id)
    if p is None:
        raise HTTPException(status_code=404, detail="project not found")

    async def _load():
        return (
            await session.execute(
                select(WorkflowRun)
                .where(WorkflowRun.project_id == project_id)
                .options(selectinload(WorkflowRun.node_runs))
            )
        ).scalar_one_or_none()

    created = False
    if await _load() is None:
        wf_id = await _get_default_workflow_id(session)
        if wf_id is None:
            raise HTTPException(status_code=404, detail="run not found")
        try:
            await ensure_run_for_project(project_id, wf_id, session=session)
        except ValueError as exc:  # сценарий по умолчанию не найден в базе
            raise HTTPException(status_code=404, detail="run not found") from exc
        created = True
    changed = await sync_run_snapshot_from_canvas_graph(session, p)
    if created or changed:
        await commit_with_retry(session)
    run = await _load()
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    from app.services.node_progress import project_run_progress

    return await project_run_progress(session, p, run)


@router.post("/{project_id}/ensure-run")
async def ensure_project_run(project_id: int, session: AsyncSession = Depends(get_session)) -> dict[str, int]:
    """Гарантирует WorkflowRun для проекта (связь с графом в БД)."""
    p = await session.get(Project, project_id)
    if p is None:
        raise HTTPException(status_code=404, detail="project not found")
    wf_id = await _get_default_workflow_id(session)
    if wf_id is None:
        raise HTTPException(status_code=404, detail="default workflow not found")
    run_id = await ensure_run_for_project(project_id, wf_id, session=session)
    await commit_with_retry(session)
    return {"run_id": run_id}


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: int, session: AsyncSession = Depends(get_session)) -> None:
    p = await session.get(Project, project_id)
    if p is None:
        raise HTTPException(status_code=404, detail="project not found")
    remove_project_from_layout(project_id)
    await session.delete(p)
    await commit_with_retry(session)
    await publish_project_event(project_id, event_type="project_deleted")


@router.patch("/{project_id}", response_model=ProjectDetail)
async def patch_project(
    project_id: int,
    payload: dict,
    session: AsyncSession = Depends(get_session),
) -> Project:
    """Частичное обновление полей проекта (для inspector-панели)."""
    p = await session.get(Project, project_id)
    if p is None:
        raise HTTPException(status_code=404, detail="project not found")
    # Режим механики immutable: проект живёт в механике создания.
    # Неизвестные ключи ниже молча игнорируются, поэтому запрет явный.
    if "pipeline_mode" in payload or "pipelineMode" in payload:
        raise HTTPException(status_code=400, detail="pipeline_mode is immutable")
    from app.generation_options import (
        IMAGE_GENERATORS_BY_ID,
        VIDEO_GENERATORS_BY_ID,
        clamp_image_resolution_id,
    )

    # Нормализация camelCase алиасов из React Flow канваса / фронтенда
    if "imageResolution" in payload and "image_resolution" not in payload:
        payload["image_resolution"] = payload.pop("imageResolution")
    if "aspectRatio" in payload and "aspect_ratio" not in payload:
        payload["aspect_ratio"] = payload.pop("aspectRatio")
    if "videoResolution" in payload and "video_resolution" not in payload:
        payload["video_resolution"] = payload.pop("videoResolution")
    if "imageGenerator" in payload and "image_generator" not in payload:
        payload["image_generator"] = payload.pop("imageGenerator")
    if "videoGenerator" in payload and "video_generator" not in payload:
        payload["video_generator"] = payload.pop("videoGenerator")
    if "autoMode" in payload and "auto_mode" not in payload:
        payload["auto_mode"] = payload.pop("autoMode")

    img_gid = payload.get("image_generator")
    if "image_generator" in payload and img_gid and img_gid not in IMAGE_GENERATORS_BY_ID:
        raise HTTPException(status_code=400, detail=f"unknown image_generator: {img_gid}")
    vid_gid = payload.get("video_generator")
    if "video_generator" in payload and vid_gid and vid_gid not in VIDEO_GENERATORS_BY_ID:
        raise HTTPException(status_code=400, detail=f"unknown video_generator: {vid_gid}")
    ALLOWED = {
        "title",
        "topic",
        "hero_mode",
        "general_plan",
        "hero_description",
        "script_text",
        "image_generator",
        "aspect_ratio",
        "image_resolution",
        "image_quality",
        "image_relax",
        "video_generator",
        "video_resolution",
        "video_relax",
        "hero_count",
        "hero_descriptions",
        "hero_variations",
        "hero_variation_modifiers",
        "item_descriptions",
        "item_variations",
        "enrich_slots_count",
        "prompt_overrides",
        "gpt_text_overrides",
        "auto_mode",
        "meta",
    }
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.canvas_graph import canvas_graph_from_meta, sync_run_snapshot_from_canvas_graph
    from app.services.chatgpt_xlsx import save_voiceover_text
    from app.services.content_locks import lock_ui_field
    from app.services.project_control import on_auto_mode_changed
    from app.services.project_meta import apply_project_meta_patch

    was_auto = bool(p.auto_mode)
    topic_changed = False
    for k, v in payload.items():
        if k == "meta":
            apply_project_meta_patch(p, v, source="patch_project")
            flag_modified(p, "meta")
            continue
        if k in ALLOWED:
            if k == "topic" and (getattr(p, "topic", None) or "") != (v or ""):
                topic_changed = True
            setattr(p, k, v)
            if k in ("prompt_overrides", "gpt_text_overrides"):
                flag_modified(p, k)
    if "image_generator" in payload:
        p.image_resolution = clamp_image_resolution_id(p.image_generator, p.image_resolution)
    # Контроль только ИИ — ручной режим убран.
    meta_now = dict(p.meta or {}) if isinstance(p.meta, dict) else {}
    if meta_now.get("ai_control") is not True:
        meta_now["ai_control"] = True
        p.meta = meta_now
        flag_modified(p, "meta")
    if "auto_mode" in payload:
        on_auto_mode_changed(p, was_auto=was_auto, now_auto=bool(p.auto_mode))
        flag_modified(p, "meta")
    if "script_text" in payload:
        text = (payload.get("script_text") or "").strip()
        save_voiceover_text(p, p.data_dir / "voiceover.txt", text)
        lock_ui_field(p, "script_text")
        flag_modified(p, "meta")
    if topic_changed:
        from app.services.gpt_text_builder import refresh_topic_line_in_text
        from app.storage.project_sheet import ProjectSheet

        overrides = dict(p.gpt_text_overrides or {})
        refreshed = False
        for code, text in list(overrides.items()):
            if not isinstance(text, str) or not text.strip():
                continue
            new_text = refresh_topic_line_in_text(text, p.topic or "")
            if new_text != text:
                overrides[code] = new_text
                refreshed = True
        if refreshed:
            p.gpt_text_overrides = overrides
            flag_modified(p, "gpt_text_overrides")
        xlsx = p.data_dir / "project.xlsx"
        if xlsx.is_file():
            try:
                ProjectSheet(file_path=xlsx).write_general(
                    topic=p.topic,
                    slug=p.slug,
                    hero_mode=p.hero_mode,
                    status=p.status.value,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "patch_project #{}: write_general topic failed: {}",
                    project_id,
                    exc,
                )
    if "meta" in payload and canvas_graph_from_meta(p.meta if isinstance(p.meta, dict) else {}):
        await sync_run_snapshot_from_canvas_graph(session, p)
    if "prompt_overrides" in payload:
        from app.services.prompt_active_global import sync_global_active_from_overrides

        sync_global_active_from_overrides(p.prompt_overrides if isinstance(p.prompt_overrides, dict) else {})
    p.updated_at = datetime.utcnow()
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(project_id, event_type="project_updated")
    return p


def _media_frame_label(frame: Frame, art: Any) -> str:
    """Код кадра для просмотра: шот из метаданных или карточки текущих Шотов."""
    meta = dict(art.meta or {}) if art is not None else {}
    shot_id = str(meta.get("shot_id") or "").strip()
    if shot_id:
        return shot_id
    try:
        shot_no = int(meta.get("shot") or 0)
    except (TypeError, ValueError):
        shot_no = 0
    attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
    cards = attrs.get("кадры")
    if isinstance(cards, list) and 1 <= shot_no <= len(cards):
        card = cards[shot_no - 1]
        if isinstance(card, dict):
            code = str(card.get("id") or "").strip()
            if code:
                return code
    return f"Кадр {frame.number}"


@router.get("/{project_id}/media-review")
async def media_review(
    project_id: int,
    kind: str = Query("images", pattern="^(images|videos)$"),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """Кадры с путями к последним scene_image / scene_video для визуального HITL."""
    artifact_kind = ArtifactKind.scene_image if kind == "images" else ArtifactKind.scene_video
    from app.services.db_v2 import ARCHIVE_NUMBER_FROM, frame_is_archived

    frames = [
        fr
        for fr in (
            (
                await session.execute(
                    select(Frame)
                    .where(Frame.project_id == project_id, Frame.number < ARCHIVE_NUMBER_FROM)
                    .options(selectinload(Frame.artifacts))
                    .order_by(Frame.number.asc())
                )
            )
            .scalars()
            .all()
        )
        if not frame_is_archived(fr)
    ]
    out: list[dict] = []
    for fr in frames:
        arts = [a for a in fr.artifacts if a.kind == artifact_kind]
        arts.sort(key=lambda a: a.id, reverse=True)
        art = arts[0] if arts else None
        out.append(
            {
                "frame_id": fr.id,
                "number": fr.number,
                "label": _media_frame_label(fr, art),
                "voiceover_text": fr.voiceover_text,
                "image_prompt": fr.image_prompt,
                "animation_prompt": fr.animation_prompt,
                "status": fr.status.value if hasattr(fr.status, "value") else str(fr.status),
                "artifact_uuid": art.uuid if art else None,
                "file_path": art.path if art else None,
                "preview_url": (f"/api/files?path={art.path}" if art and art.path else None),
            }
        )
    if kind == "images" and out:
        # Картинки по кадрам-шотам (S1-K1…): на сцену их несколько, поэтому
        # одна плитка на сцену не показывает работу шага. Если такие PNG есть —
        # отдаём их вместо сцен, с подписью кода кадра.
        shot_rows = await _shot_image_rows(session, project_id, frames, kind)
        if shot_rows:
            return shot_rows
    return out


def _shot_card_prompt(card: dict | None, *, end: bool) -> str:
    """Промт, которым реально рисовался шот (V2 start/end или legacy)."""
    if not isinstance(card, dict):
        return ""
    v2 = card.get("image_prompt")
    if isinstance(v2, dict):
        part = v2.get("end" if end else "start")
        if isinstance(part, dict):
            prompt = str(part.get("prompt") or "").strip()
            if prompt:
                return prompt
        fallback = str(v2.get("prompt") or "").strip()
        if fallback:
            return fallback
    keys = (
        ("промт_картинки_конец", "промт_конец")
        if end
        else ("промт_картинки", "промт_старт", "промт")
    )
    for key in keys:
        prompt = str(card.get(key) or "").strip()
        if prompt:
            return prompt
    return ""


async def _shot_image_rows(
    session: AsyncSession,
    project_id: int,
    frames: list[Frame],
    kind: str,
) -> list[dict]:
    from app.models import Artifact

    rows = (
        (
            await session.execute(
                select(Artifact).where(
                    Artifact.project_id == project_id,
                    Artifact.kind == ArtifactKind.scene_image,
                )
            )
        )
        .scalars()
        .all()
    )
    by_number: dict[int, Frame] = {fr.number: fr for fr in frames}
    out: list[dict] = []
    for art in rows:
        meta = dict(art.meta or {})
        shot_id = str(meta.get("shot_id") or "").strip()
        if not shot_id or not art.path:
            continue
        frame = by_number.get(int(meta.get("frame_number") or 0))
        is_end = shot_id.upper().endswith("-END")
        base_shot_id = shot_id[:-4] if is_end else shot_id
        card = None
        if frame is not None:
            attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
            card = next(
                (
                    c
                    for c in (attrs.get("кадры") or [])
                    if isinstance(c, dict) and str(c.get("id") or "") == base_shot_id
                ),
                None,
            )
        prompt = _shot_card_prompt(card, end=is_end)
        version = meta.get("mtime")
        preview = (
            f"/api/artifacts/{art.uuid}/file?v={version}"
            if art.uuid and isinstance(version, int)
            else f"/api/files?path={art.path}"
        )
        out.append(
            {
                "frame_id": frame.id if frame is not None else 0,
                "number": frame.number if frame is not None else 0,
                "label": shot_id,
                "voiceover_text": "",
                "image_prompt": prompt,
                "animation_prompt": "",
                "status": "generated",
                "artifact_uuid": art.uuid,
                "file_path": art.path,
                "preview_url": preview,
                "kind": kind,
            }
        )
    out.sort(
        key=lambda r: (
            int(r["number"] or 0),
            int("".join(ch for ch in str(r["label"]) if ch.isdigit()) or 0),
        )
    )
    return out


async def _from_action_layer(action_operator: str | None, action_plan: str | None = None) -> bool:
    """▶ дала задача чата (слой действий), а не человек в Studio.

    Заголовки ``X-Action-Layer-Operator``/``X-Action-Layer-Plan`` шлёт только
    ActionContext.call, вместе с токеном оператора. Чат — когда оператор или создатель
    плана ``orchestrator:task-N``; панель «Действия» и Studio — человек.
    """
    from app.services.action_layer.chat_caller import is_chat_caller

    return await is_chat_caller(action_operator, action_plan)


@router.post("/{project_id}/steps/{step_code}/run", response_model=ProjectDetail)
async def run_project_step(
    project_id: int,
    step_code: str,
    dry_run: bool = False,
    node_key: str | None = None,
    mode: str = Query("resume", pattern="^(full|resume)$"),
    force_wipe: bool | None = None,
    only_node: bool = False,
    scene_numbers: Annotated[list[int] | None, Query()] = None,
    run_cap_credits: Annotated[float | None, Query(gt=0, le=1_000_000)] = None,
    run_tag: Annotated[str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")] = None,
    action_operator: Annotated[str | None, Header(alias="X-Action-Layer-Operator")] = None,
    action_plan: Annotated[str | None, Header(alias="X-Action-Layer-Plan")] = None,
    request: Request = None,  # type: ignore[assignment]
    session: AsyncSession = Depends(get_session),
) -> Project:
    """Запустить шаг: статус → running, воркер выполнит advance_project.
    only_node=true (excel_gpt + node_key): после ноды цепочка по стрелкам не идёт.
    run_cap_credits + run_tag (чат с автопродвижением): потолок трат на всю цепочку,
    воркер останавливает её на превышении. Запуск без них снимает прежний потолок.
    Wipe только при явном force_wipe=true. mode=full без force_wipe — как resume
    (старый UI слал full на каждый ▶ и сжигал выход).
    """
    p = await session.get(Project, project_id)
    if p is None:
        raise HTTPException(status_code=404, detail="project not found")
    # A partial run is explicit, single-node, and validated before any state change.
    from app.services.plan_cinema.scene_scope import SCOPE_KEY, select_scenes, validate_scene_numbers

    requested_scope = None
    if scene_numbers is not None:
        if not only_node or not node_key or force_wipe is True:
            raise HTTPException(status_code=400, detail="Выбор сцен требует only_node=true, node_key и запуск без wipe")
        if step_code not in {"excel_gpt", "img", "bg"}:
            raise HTTPException(status_code=400, detail="Выбор сцен не поддерживается этим шагом")
        if step_code == "excel_gpt":
            from app.services.plan_cinema.nodes import plan_cinema_node_spec

            spec = plan_cinema_node_spec(node_key)
            if spec is None or spec.kind not in {"logic", "shots", "backgrounds", "prompts_v2"}:
                raise HTTPException(status_code=400, detail="Эта нода не поддерживает выбор сцен")
        try:
            requested_scope = validate_scene_numbers(scene_numbers)
            from app.services.plan_cinema.apply import load_scenes

            select_scenes(await load_scenes(session, p), requested_scope)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Кто просит запуск: без этого не понять, нода стартовала «сама» или её
    # дёрнули из браузера/агента. Пишем клиента, UA, referer и заголовки слоя действий.
    try:
        _client = "?"
        _ua = _ref = ""
        if request is not None:
            _client = request.client.host if request.client else "?"
            _ua = request.headers.get("user-agent", "")[:140]
            _ref = request.headers.get("referer", "")[:140]
        logger.info(
            "[#{}] steps/{}/run: node={} mode={} only_node={} force_wipe={} dry_run={} "
            "auto_mode={} client={} ua={!r} ref={!r} act_operator={!r} act_plan={!r}",
            project_id,
            step_code,
            node_key,
            mode,
            only_node,
            force_wipe,
            dry_run,
            bool(p.auto_mode),
            _client,
            _ua,
            _ref,
            action_operator,
            action_plan,
        )
    except Exception:  # noqa: BLE001
        logger.debug("run_project_step: caller log failed", exc_info=True)
    if dry_run:
        from app.web.studio_dry_run import validate_project_step_dry_run

        try:
            payload = await validate_project_step_dry_run(session, p, step_code)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        await publish_project_event(
            project_id,
            event_type="step_dry_run_ok",
            payload=payload,
        )
        return p
    resolved_force_wipe = force_wipe
    from sqlalchemy.orm.attributes import flag_modified

    from app.services import node_jobs, spend_guard
    from app.services.plan_cinema.nodes import is_plan_cinema_node
    from app.services.project_steps import manual_start_is_busy, queue_manual_start

    # Параллельные ноды: нода «кино по плану» исполняется по своему node_key и
    # от Project.status не зависит (run_plan_cinema_node). Если проект уже
    # занят другой работой, а слот общего бюджета свободен — запускаем ноду
    # сразу, а не ставим в очередь до конца чужого шага. Полный перезапуск с
    # wipe и запуск по выбору сцен идут прежним путём: они меняют глобальное
    # состояние шага.
    parallel_excel = bool(step_code == "excel_gpt" and node_key and is_plan_cinema_node(node_key))
    parallel_step = bool(node_key) and node_jobs.supports_parallel_step(step_code)
    if (
        (parallel_excel or parallel_step)
        and requested_scope is None
        # Scene scope belongs to the running owner; a parallel full start must
        # wait rather than inherit or clear that owner's selection.
        and not (p.meta or {}).get(SCOPE_KEY)
        and not (parallel_excel and resolved_force_wipe is True)
        and not node_jobs.is_node_job_live(project_id, str(node_key))
        and (manual_start_is_busy(p, step_code, node_key) or node_jobs.project_has_live_jobs(project_id))
        and node_jobs.node_slots_free() > 0
    ):
        if parallel_step:
            node_jobs.spawn_step_node_job(
                project_id, step_code, str(node_key), force_wipe=resolved_force_wipe is True
            )
        else:
            node_jobs.spawn_excel_node_job(project_id, str(node_key))
        logger.info(
            "[#{}] steps/{}/run: нода {} → параллельный запуск (свободных слотов {})",
            project_id,
            step_code,
            node_key,
            node_jobs.node_slots_free(),
        )
        await publish_project_event(
            project_id,
            event_type="project_updated",
            payload={"step": step_code, "node_key": str(node_key), "status": p.status.value},
        )
        return p

    # Queue before changing the live node's scope, budget, stop key or outputs.
    if manual_start_is_busy(p, step_code, node_key):
        queue_manual_start(
            p, step_code, node_key=node_key, force_wipe=resolved_force_wipe,
            mode=mode, only_node=only_node, waiting_step=p.status.value,
            keep_chat_owner=await _from_action_layer(action_operator, action_plan),
            meta_patch={
                SCOPE_KEY: ({"node_key": node_key, "scene_numbers": requested_scope,
                             "previous_status": p.status.value} if requested_scope is not None else None),
                spend_guard.CHAIN_BUDGET_META: (
                    spend_guard.chain_budget_meta(project_id, run_cap_credits, run_tag)
                    if run_cap_credits is not None and run_tag else None
                ),
            },
        )
        await commit_with_retry(session)
        await session.refresh(p)
        await publish_project_event(
            project_id, event_type="project_updated",
            payload={"step": step_code, "status": p.status.value},
        )
        return p

    _meta = dict(p.meta or {})
    if requested_scope is None:
        _meta.pop(SCOPE_KEY, None)
    else:
        _meta[SCOPE_KEY] = {
            "node_key": node_key, "scene_numbers": requested_scope,
            "previous_status": p.status.value,
        }
    if run_cap_credits is not None and run_tag:
        _meta[spend_guard.CHAIN_BUDGET_META] = spend_guard.chain_budget_meta(
            project_id, run_cap_credits, run_tag
        )
    else:
        _meta.pop(spend_guard.CHAIN_BUDGET_META, None)
    # Стоп-ключ only_node и потолок цепочки пишем ДО start_step и коммитим —
    # иначе воркер успевает взять проект без них и цепочка идёт дальше.
    if only_node and node_key:
        _meta["excel_gpt_stop_after_key"] = node_key
    # Перезапуск одной excel_gpt-ноды: wipe в start_step целится в
    # active_excel_gpt_node_key — выставляем именно эту ноду, чтобы не
    # снести результат соседа, и стираем её старые ответы заранее.
    if resolved_force_wipe is True and node_key and step_code == "excel_gpt":
        _meta["active_excel_gpt_node_key"] = node_key
    if _meta != dict(p.meta or {}):
        p.meta = _meta
        flag_modified(p, "meta")
        await commit_with_retry(session)
        await session.refresh(p)
    if resolved_force_wipe is True and node_key and step_code == "excel_gpt":
        from app.services.excel_gpt_node import wipe_node_outputs

        removed = await wipe_node_outputs(session, p, str(node_key))
        if removed:
            logger.info(
                "[#{}] restart node {}: стёрты старые ответы {}",
                project_id,
                node_key,
                removed,
            )
    try:
        await start_step(
            session,
            p,
            step_code,
            node_key=node_key,
            require_node_fsm=True,
            explicit_ui_start=True,
            force_wipe=resolved_force_wipe,
            keep_chat_owner=await _from_action_layer(action_operator, action_plan),
            queue_if_busy=True,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await commit_with_retry(session)
    await session.refresh(p)
    await sync_run_for_project(project_id)
    try:
        from app.services.pipeline_worker import wake_worker
        wake_worker()
    except Exception:
        pass
    await publish_project_event(
        project_id,
        event_type="project_updated",
        payload={"step": step_code, "status": p.status.value},
    )
    return p


@router.post("/{project_id}/vision-decision", response_model=ProjectDetail)
async def vision_decision(
    project_id: int,
    action: Annotated[str, Body(embed=True)],
    session: AsyncSession = Depends(get_session),
) -> Project:
    """Этап 4 (A.4): явное решение оператора после vision-паузы.

    ``more_rounds`` — «ещё N кругов»: сброс сквозного счётчика + снятие
    pause_reason (рестарт check-ноды — существующим run_step).
    ``accept_pending`` — «принять как есть»: pending-кадры →
    vision_accepted_by_operator. Ручной перезапуск ноды без решения
    счётчик НЕ сбрасывает.
    """
    from app.services.vision_check_loop import apply_vision_decision

    p = await session.get(Project, project_id)
    if p is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        result = apply_vision_decision(p, action)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await commit_with_retry(session)
    await session.refresh(p)
    await publish_project_event(
        project_id,
        event_type="vision_decision",
        payload=result,
    )
    return p
