"""Gallery and explicit node-local card actions for Locations."""
from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from fastapi import APIRouter, Body, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Project
from app.services.plan_cinema import location_card_actions as actions
from app.services.plan_cinema.locations_render import gallery
from app.web.deps import get_session

router = APIRouter(prefix="/projects", tags=["locations"])


class LocationCreate(BaseModel):
    name: str = "Новая локация"
    description: str = ""
    prompt: str = ""


class LocationEdit(BaseModel):
    name: str | None = None
    description: str | None = None
    prompt: str | None = None


class LocationRegenerate(BaseModel):
    """Тело «перегенерировать»: полный новый промт от агента проверки.

    Пусто — прежнее поведение: карточка рисуется своим сохранённым промтом.
    Заданный промт уходит в ``meta.location_card_overrides[code].prompt`` до
    генерации, поэтому правка переживает повторную перерисовку карточки.
    """

    prompt: str | None = None


async def _project(session: AsyncSession, project_id: int) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return project


async def _action(result: Awaitable[Any]) -> Any:
    try:
        return await result
    except actions.CardNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except actions.CardBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except actions.CardGenerationError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{project_id}/locations")
async def list_location_images(project_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    return await gallery(session, await _project(session, project_id))


@router.post("/{project_id}/locations")
async def create_location_card(
    project_id: int, body: LocationCreate, session: AsyncSession = Depends(get_session),
) -> dict:
    project = await _project(session, project_id)
    return {"item": await _action(actions.create_card(session, project, body.model_dump()))}


@router.patch("/{project_id}/locations/{code}")
async def edit_location_card(
    project_id: int, code: str, body: LocationEdit, session: AsyncSession = Depends(get_session),
) -> dict:
    project = await _project(session, project_id)
    return {"item": await _action(actions.edit_card(session, project, code, body.model_dump(exclude_unset=True)))}


@router.post("/{project_id}/locations/{code}/regenerate")
async def regenerate_location_card(
    project_id: int,
    code: str,
    body: LocationRegenerate | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Перерисовать карточку локации; новый промт — в оверрайд карточки.

    Промт сохраняется в ``meta.location_card_overrides[code].prompt``: его читает
    ``card_spec`` при сборке промта карточки, поэтому и эта перерисовка, и
    следующая ручная пойдут по новому тексту.
    """
    project = await _project(session, project_id)
    prompt = (body.prompt or "").strip() if body else ""
    if prompt:
        await _action(actions.edit_card(session, project, code, {"prompt": prompt}))
    item = await _action(actions.regenerate_card(session, project, code))
    from app.services.node_sheet_check import notify_new_image

    notify_new_image(project_id, "locations", f"loc:{code}")
    return {"item": item}


@router.post("/{project_id}/locations/{code}/image")
async def upload_location_image(
    project_id: int, code: str, file: UploadFile = File(...), session: AsyncSession = Depends(get_session),
) -> dict:
    project = await _project(session, project_id)
    return {"item": await _action(actions.upload_card_image(session, project, code, await file.read()))}


@router.delete("/{project_id}/locations/{code}")
async def delete_location_card(
    project_id: int, code: str, session: AsyncSession = Depends(get_session),
) -> dict:
    project = await _project(session, project_id)
    await _action(actions.delete_card(session, project, code))
    return {"ok": True, "code": code}
