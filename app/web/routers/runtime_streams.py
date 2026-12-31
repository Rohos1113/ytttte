"""Глобальные потоки Studio: параллель проектов + defaults Outsee/check."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.services import runtime_streams as rs
from app.settings import settings

router = APIRouter(prefix="/runtime-streams", tags=["runtime-streams"])


class RuntimeStreamsPatch(BaseModel):
    worker_max_parallel: int | None = Field(None, ge=rs.WORKER_MIN, le=rs.WORKER_MAX)
    default_outsee_streams: int | None = Field(None, ge=0, le=4)
    default_check_streams: int | None = Field(None, ge=0, le=10)


@router.get("")
async def get_runtime_streams() -> dict[str, Any]:
    cfg = rs.load_runtime_streams()
    from app.services.node_jobs import active_node_jobs
    from app.services.step_cancel import active_advance_count

    # Нагрузка = продвижения проектов + параллельные ноды: они делят один
    # бюджет, и панель должна показывать занятость именно его.
    busy = active_advance_count() + active_node_jobs()
    return {
        **cfg,
        "worker_busy": busy,
        "create_max_parallel_outsee": int(getattr(settings, "create_max_parallel_outsee", 4) or 4),
        "limits": {
            "worker_max_parallel": [rs.WORKER_MIN, rs.WORKER_MAX],
            "default_outsee_streams": [rs.OUTSEE_MIN, rs.OUTSEE_MAX],
            "default_check_streams": [rs.CHECK_MIN, rs.CHECK_MAX],
        },
    }


@router.patch("")
async def patch_runtime_streams(body: RuntimeStreamsPatch, request: Request) -> dict[str, Any]:
    changes = body.model_dump(exclude_none=True)
    if "worker_max_parallel" in changes:
        # Окно параллели очереди одно на всю студию: в режиме учётных записей
        # его меняет только админ (участник менял бы скорость всем клиентам).
        from app.web.engine_access import require_engine_admin

        await require_engine_admin(request)
    rs.save_runtime_streams(changes)
    from app.services.pipeline_worker import wake_worker

    wake_worker()
    return await get_runtime_streams()
