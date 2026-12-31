"""Нода «Локации»: каноническое изображение каждого физического места."""
from __future__ import annotations

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Project, ProjectStatus


class LocationsGenerationError(RuntimeError):
    """The operator must explicitly authorize another paid generation attempt."""

    requires_explicit_retry = True


async def run(session: AsyncSession, project: Project, bot: object | None = None) -> None:
    from app.services.plan_cinema.locations_render import consume_retry_run, render_missing

    meta = project.meta if isinstance(project.meta, dict) else {}
    retry_run = meta.get("locations_retry_run")
    try:
        await render_missing(session, project, retry_run=retry_run)
    finally:
        # Per-location commits already preserve results. Consume this run's
        # authorization even on cancellation, but never erase a newer UI click.
        await consume_retry_run(session, project, retry_run)
    failures = (project.meta or {}).get("location_render_failures") or {}
    failed_codes = failures.get("codes") if isinstance(failures, dict) else None
    if failed_codes:
        # Владелец: незавершённые локации не должны валить шаг и блокировать
        # цепочку. Готовые изображения сохранены, проблемные — пропущены и
        # повторятся новым ручным ▶.
        errors = failures.get("errors") or {}
        reasons = "; ".join(f"{code}: {errors[code]}" for code in failed_codes[:2] if errors.get(code))
        logger.warning(
            "[#{}] локации пропущены: {}{}",
            getattr(project, "id", "?"),
            ", ".join(str(code) for code in failed_codes),
            (". Причины: " + reasons if reasons else ""),
        )
    project.status = ProjectStatus.locations_ready
    await session.commit()
