"""REST: /api/projects/{id}/frames."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import commit_with_retry
from app.models import Artifact, ArtifactKind, Frame, FrameStatus, Project
from app.services.artifact_recovery import archive_older_frame_clips
from app.services.db_v2 import ARCHIVE_NUMBER_FROM, frame_is_archived
from app.services.img_streams import VIDEO_INFLIGHT_ATTR
from app.services.plan_shot2 import SHOT2_STATUS_ATTR
from app.web.deps import get_session
from app.web.schemas import FrameDTO, UpdateFrameRequest

router = APIRouter(prefix="/projects/{project_id}/frames", tags=["frames"])


@router.get("", response_model=list[FrameDTO])
async def list_frames(
    project_id: int,
    include_archived: bool = False,
    light: bool = False,
    session: AsyncSession = Depends(get_session),
) -> list[Any]:
    """Список кадров проекта.

    ``light=true`` — для канваса/превью: без тяжёлого ``attrs`` (там лежат
    списки «кадры» на десятки мегабайт). Полный ``attrs`` нужен только
    редакторам шотов и берётся обычным запросом.
    """
    if light:
        from app.services.db_v2 import live_frame_sql_conditions

        columns = (
            Frame.id,
            Frame.project_id,
            Frame.number,
            Frame.voiceover_text,
            Frame.meaning,
            Frame.transition_from,
            Frame.transition_to,
            Frame.duration_seconds,
            Frame.start_ts,
            Frame.end_ts,
            Frame.image_prompt,
            Frame.animation_prompt,
            Frame.status,
        )
        stmt = select(*columns).where(Frame.project_id == project_id)
        if not include_archived:
            stmt = stmt.where(*live_frame_sql_conditions())
        rows = (
            await session.execute(stmt.order_by(Frame.number.asc()))
        ).all()
        out: list[dict[str, Any]] = []
        for row in rows:
            data = row._mapping
            status = data["status"]
            out.append(
                {
                    "id": data["id"],
                    "project_id": data["project_id"],
                    "number": data["number"],
                    "voiceover_text": data["voiceover_text"] or "",
                    "meaning": data["meaning"],
                    "transition_from": data["transition_from"],
                    "transition_to": data["transition_to"],
                    "duration_seconds": data["duration_seconds"],
                    "start_ts": data["start_ts"],
                    "end_ts": data["end_ts"],
                    "image_prompt": data["image_prompt"],
                    "animation_prompt": data["animation_prompt"],
                    "status": getattr(status, "value", status),
                    "attrs": {},
                }
            )
        return out

    full_stmt = select(Frame).where(Frame.project_id == project_id)
    if not include_archived:
        full_stmt = full_stmt.where(Frame.number < ARCHIVE_NUMBER_FROM)
    frame_rows = (
        (
            await session.execute(
                full_stmt.order_by(Frame.number.asc())
            )
        )
        .scalars()
        .all()
    )
    if not include_archived:
        frame_rows = [f for f in frame_rows if not frame_is_archived(f)]
    return list(frame_rows)


@router.get("/{frame_id}", response_model=FrameDTO)
async def get_frame(project_id: int, frame_id: int, session: AsyncSession = Depends(get_session)) -> Frame:
    f = await session.get(Frame, frame_id)
    if f is None or f.project_id != project_id:
        raise HTTPException(status_code=404, detail="frame not found")
    return f


@router.patch("/{frame_id}", response_model=FrameDTO)
async def patch_frame(
    project_id: int,
    frame_id: int,
    payload: UpdateFrameRequest,
    session: AsyncSession = Depends(get_session),
) -> Frame:
    f = await session.get(Frame, frame_id)
    if f is None or f.project_id != project_id:
        raise HTTPException(status_code=404, detail="frame not found")
    data = payload.model_dump(exclude_unset=True)
    if "status" in data and data["status"] is not None:
        try:
            data["status"] = FrameStatus(data["status"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"invalid frame status: {data['status']}") from e
    for k, v in data.items():
        setattr(f, k, v)
    await session.commit()
    await session.refresh(f)
    return f


@router.post("/{frame_id}/regenerate-video")
async def regenerate_frame_video(
    project_id: int,
    frame_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сбросить клип кадра, чтобы шаг видео собрал его заново.

    Старые ``clip_NNN_*.mp4`` обоих shot уезжают в ``old/videos/``, запись
    Artifact ``scene_video`` кадра удаляется, флаги генерации
    (``video_gen_skip`` / ``video_inflight`` / ``video_gen_fail_count`` и
    ``shot2_status``) снимаются — иначе кадр остался бы «пропущенным».
    """
    # Шаг видео тянет за собой ботов — импорт только в момент вызова ручки.
    from app.orchestrator.steps.generate_videos import VIDEO_FAIL_ATTR, VIDEO_SKIP_ATTR

    f = await session.get(Frame, frame_id)
    if f is None or f.project_id != project_id:
        raise HTTPException(status_code=404, detail="frame not found")

    project = await session.get(Project, project_id)
    if project is not None:
        videos_dir = project.data_dir / "videos"
        if videos_dir.is_dir():
            keep = videos_dir / "__regenerate_none__.mp4"
            for shot in (1, 2):
                archive_older_frame_clips(videos_dir, f.number, shot=shot, keep=keep)

    await session.execute(
        delete(Artifact).where(
            Artifact.project_id == project_id,
            Artifact.frame_id == frame_id,
            Artifact.kind == ArtifactKind.scene_video,
        )
    )

    attrs = dict(f.attrs or {})
    for key in (
        VIDEO_SKIP_ATTR,
        VIDEO_INFLIGHT_ATTR,
        VIDEO_FAIL_ATTR,
        SHOT2_STATUS_ATTR,
        "video_inflight",  # имя из форка заказчика: могло попасть в старые кадры
    ):
        attrs.pop(key, None)
    f.attrs = attrs
    # У форка тут FrameStatus.ready, которого в нашей модели нет: откатываем
    # кадр ровно на шаг назад — к промту анимации (или к картинке, если промта
    # ещё нет). Раньше video_generated шаг видео считал кадр сделанным.
    if f.status in (FrameStatus.video_generated, FrameStatus.video_approved, FrameStatus.done):
        f.status = (
            FrameStatus.animation_prompt_ready
            if (f.animation_prompt or "").strip()
            else FrameStatus.image_approved
        )
    await commit_with_retry(session)
    return {"ok": True, "frame_id": frame_id, "frame_number": f.number}
