"""REST API ноды «Озвучка»: реплики по персонажам и утверждение голосов.

Панель ноды читает ``GET /projects/{id}/voice-cast``: кто говорит, сколько
реплик, какие эмоции и утверждён ли голос. Кнопка «Утвердить» пишет
``PUT /projects/{id}/voice-cast``; голос хранится в реестре персонажей
(``Entity.attrs``), поэтому утверждение не теряется при переносе канваса.

Маршруты намеренно только чтение/запись выбора голоса: сама озвучка идёт
шагом ``audio`` (``app/services/dialogue_audio.py``), отдельного «запуска
TTS» из панели нет — иначе легко запустить платный синтез мимо очереди.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Frame, Project

from app.services.voice_cast import (
    cast_status,
    character_images,
    collect_dialogue_lines,
    load_characters,
    save_assignments,
    speaker_cards,
)
from app.web.deps import get_session

router = APIRouter(prefix="/projects", tags=["voice-cast"])


class VoiceSlot(BaseModel):
    """Выбор голоса одного персонажа."""

    voice_id: str = ""
    voice_name: str = ""
    approved: bool | None = None


class VoiceCastPatch(BaseModel):
    """Тело ``PUT``: ``{"voices": {"c01": {...}}}``."""

    voices: dict[str, VoiceSlot] = Field(default_factory=dict)


def _project_or_404(project: Project | None) -> Project:
    if project is None:
        raise HTTPException(status_code=404, detail="проект не найден")
    return project


async def _payload(session: AsyncSession, project: Project) -> dict[str, Any]:
    frames = list(
        (
            await session.execute(
                select(Frame).where(Frame.project_id == project.id).order_by(Frame.number)
            )
        )
        .scalars()
        .all()
    )
    from app.services.db_v2 import live_frames

    frames = live_frames(frames)
    lines = collect_dialogue_lines(frames)
    characters = await load_characters(session, project)
    images = await character_images(session, project)
    cards = speaker_cards(lines, characters, images)
    status = cast_status(cards, characters=characters)
    return {
        "project_id": project.id,
        "frames_total": len(frames),
        "frames_with_speech": len({line.frame_number for line in lines}),
        "lines_total": len(lines),
        "speakers": [card.as_dict() for card in cards],
        "status": status.as_dict(),
        "lines": [
            {
                "frame_number": line.frame_number,
                "order": line.order,
                "speaker": line.speaker,
                "text": line.text,
                "emotion": line.emotion,
            }
            for line in lines
        ],
    }


@router.get("/{project_id}/voice-cast")
async def get_voice_cast(
    project_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    project = _project_or_404(await session.get(Project, project_id))
    return await _payload(session, project)


@router.put("/{project_id}/voice-cast")
async def put_voice_cast(
    project_id: int,
    body: VoiceCastPatch,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    project = _project_or_404(await session.get(Project, project_id))
    if not body.voices:
        raise HTTPException(status_code=400, detail="пустой список голосов")
    try:
        result = await save_assignments(session, project, {code: slot.model_dump() for code, slot in body.voices.items()})
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()
    payload = await _payload(session, project)
    payload["applied"] = result.get("applied", 0)
    return payload

