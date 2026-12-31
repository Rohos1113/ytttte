"""Canvas-only nodes that apply location light/effects.

The two image nodes are executed by node key through their own background
runner.  They never use the base Locations/Images steps or their files.
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Project
from app.services.plan_cinema import light_images, light_jobs
from app.services.plan_cinema.location_lights import LocationLightError
from app.web.deps import get_session

router = APIRouter(prefix="/projects", tags=["light-nodes"])

ProjectSession = Annotated[AsyncSession, Depends(get_session)]


class LightVersionSelectBody(BaseModel):
    image_path: str
    image_sha256: str | None = None


async def _project(session: AsyncSession, project_id: int) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return project


def _node(project: Project, node_key: str) -> tuple[dict[str, Any], str]:
    from app.services.vibecode_catalog import find_canvas_node

    node = find_canvas_node(project.meta, node_key=node_key)
    if node is None:
        raise HTTPException(status_code=404, detail=f"нода не найдена: {node_key}")
    node_type = str(node.get("type") or "")
    if node_type not in light_jobs.ALLOWED_TYPES:
        raise HTTPException(status_code=400, detail="эта нода не является нодой света")
    return node, node_type


def _node_key_for(project: Project, node_type: str, node_key: str | None) -> str:
    if node_key:
        node, _ = _node(project, node_key)
        actual = str(node.get("type") or "")
        if actual != node_type:
            raise HTTPException(status_code=400, detail=f"нода {node_key} — это {actual}, а не {node_type}")
        return node_key
    from app.services.vibecode_catalog import find_canvas_node

    found = find_canvas_node(project.meta, node_type=node_type)
    key = str((found or {}).get("id") or "")
    if not found or not key:
        raise HTTPException(status_code=404, detail=f"на канвасе нет ноды {node_type}")
    return key


@router.get("/{project_id}/lighting/profiles")
async def get_light_profiles(project_id: int, session: ProjectSession) -> dict[str, Any]:
    project = await _project(session, project_id)
    try:
        return light_images.active_profiles_payload(project)
    except LocationLightError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{project_id}/lighting/locations")
async def list_lit_locations(project_id: int, session: ProjectSession) -> dict[str, Any]:
    project = await _project(session, project_id)
    try:
        return await light_images.location_gallery(session, project)
    except LocationLightError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{project_id}/lighting/frames")
async def list_lit_frames(project_id: int, session: ProjectSession) -> dict[str, Any]:
    project = await _project(session, project_id)
    try:
        return await light_images.frame_gallery(session, project)
    except LocationLightError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{project_id}/lighting/locations/{code}/select")
async def select_lit_location(
    project_id: int,
    code: str,
    body: LightVersionSelectBody,
    session: ProjectSession,
) -> dict[str, Any]:
    project = await _project(session, project_id)
    try:
        return await light_images.select_light_version(
            project,
            sub=light_images.LOCATIONS_SUBDIR,
            unit_key=code,
            image_path=body.image_path,
            image_sha256=body.image_sha256,
        )
    except light_images.LightImageError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{project_id}/lighting/frames/{shot_id}/select")
async def select_lit_frame(
    project_id: int,
    shot_id: str,
    body: LightVersionSelectBody,
    session: ProjectSession,
) -> dict[str, Any]:
    project = await _project(session, project_id)
    try:
        return await light_images.select_light_version(
            project,
            sub=light_images.FRAMES_SUBDIR,
            unit_key=shot_id,
            image_path=body.image_path,
            image_sha256=body.image_sha256,
        )
    except light_images.LightImageError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{project_id}/lighting/nodes/{node_key}/run")
async def run_light_node(
    project_id: int,
    node_key: str,
    session: ProjectSession,
    force: bool = Query(False),
) -> dict[str, Any]:
    project = await _project(session, project_id)
    _node(project, node_key)
    if light_jobs.is_running(project_id, node_key):
        raise HTTPException(status_code=409, detail="эта нода уже выполняется")
    if light_jobs.is_running(project_id):
        raise HTTPException(status_code=409, detail="другая нода света уже выполняется")
    task = light_jobs.spawn_light_node_job(project_id, node_key, force=force)
    if task is None:
        raise HTTPException(status_code=409, detail="эта нода уже выполняется")
    return {"started": True, "node_key": node_key}


@router.post("/{project_id}/lighting/locations/{code}/regenerate")
async def regenerate_lit_location(
    project_id: int,
    code: str,
    session: ProjectSession,
    node_key: str | None = Query(None),
) -> dict[str, Any]:
    project = await _project(session, project_id)
    key = _node_key_for(project, light_images.LOCATIONS_NODE_TYPE, node_key)
    if light_jobs.is_running(project_id):
        raise HTTPException(status_code=409, detail="нода света уже выполняется")
    try:
        result = await light_images.regenerate_location_light(
            session, project, code=code, node_key=key
        )
    except light_images.LightImageError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result


@router.post("/{project_id}/lighting/frames/{shot_id}/regenerate")
async def regenerate_lit_frame(
    project_id: int,
    shot_id: str,
    session: ProjectSession,
    node_key: str | None = Query(None),
) -> dict[str, Any]:
    project = await _project(session, project_id)
    key = _node_key_for(project, light_images.FRAMES_NODE_TYPE, node_key)
    if light_jobs.is_running(project_id):
        raise HTTPException(status_code=409, detail="нода света уже выполняется")
    try:
        result = await light_images.regenerate_frame_light(
            session, project, shot_id=shot_id, node_key=key
        )
    except light_images.LightImageError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result


__all__ = ["router"]
