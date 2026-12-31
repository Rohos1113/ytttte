"""Шаг 4c «Фоны» — PNG локаций до генерации кадров.

Нода ``backgrounds`` (тип ``backgrounds``, шаг ``bg``) в главной линии
канваса перед «Картинками». Карточки локаций пишет нода группы «Кино по
плану» (``pk_backgrounds``): ``описание``/``свет``/``время``/``промт`` в
``Entity(type="background")``. Здесь каждая карточка превращается в готовую
PNG (``data/videos/<slug>/backgrounds/f0N.png``) — с той же механикой, что у
персонажей: файл + артефакт ``background_reference`` + карточка в UI.

Готовые PNG повторно не рисуются: шаг идемпотентен, повторный ▶ дорисовывает
только недостающие фоны.

Стиль — как у «Персонажей»: промт каждой карточки собирается с STYLE-блоком
стиля проекта (``backgrounds_render.build_background_prompt``), выбранный стиль
кэшируется в ``project.meta["background_style"]`` — по нему UI показывает
стиль в результатах ноды.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Project, ProjectStatus


class BackgroundsGenerationError(RuntimeError):
    requires_explicit_retry = True


async def run(session: AsyncSession, project: Project, bot: object | None = None) -> None:
    """Отрисовать фоны и перевести проект дальше по цепочке.

    Обычный ▶ дорисовывает недостающие или изменённые фоны.
    Явный полный перезапуск перерисовывает PNG, сохраняя входные карточки.
    Без входных карточек шаг сообщает ошибку, а не пустой успех.

    Статус не откатывается: если кадры уже готовы, проект остаётся
    ``images_ready``, а не падает в ``backgrounds_ready``.
    """
    from loguru import logger
    from sqlalchemy import func, select

    from app.models import Artifact, ArtifactKind
    from app.services.plan_cinema.apply import load_backgrounds
    from app.services.plan_cinema.backgrounds_render import render_missing
    from app.services.plan_cinema.scene_scope import selected_scene_numbers

    partial = selected_scene_numbers(project) is not None
    previous_status = None
    if partial:
        raw_status = (project.meta or {}).get("plan_cinema_scene_scope", {}).get("previous_status")
        try:
            previous_status = ProjectStatus(raw_status)
        except (ValueError, TypeError) as exc:
            raise ValueError("Частичный запуск фонов требует previous_status области запуска") from exc
        if previous_status is ProjectStatus.generating_backgrounds:
            raise ValueError("previous_status частичного запуска не может быть generating_backgrounds")

    if not await load_backgrounds(session, project):
        raise RuntimeError(
            "Нет карточек фонов: сначала выполни текстовую ноду «Фоны». "
            "Перезапуск генерации изображений не должен удалять эти карточки."
        )
    meta = project.meta or {}
    # Обычный ▶ не жжёт деньги на повторной отрисовке: render_missing перерисует
    # только те карточки, у которых сменился промт или стиль (сверка отпечатка).
    # Полная перерисовка — явный флаг в meta (для ручной кнопки/скрипта).
    force = bool(meta.get("backgrounds_force_redraw")) and not bool(meta.get("auto_mode"))
    # Only start_step(explicit_ui_start=True) creates this authorization; an
    # automatic chain has no nonce, even when the project auto toggle is on.
    reference_retry_run = meta.get("background_reference_retry_run") if isinstance(meta, dict) else None
    rendered, already = await render_missing(
        session, project, force=force, reference_retry_run=reference_retry_run
    )
    if isinstance(meta, dict) and "background_reference_retry_run" in meta:
        fresh = dict(project.meta or {})
        fresh.pop("background_reference_retry_run", None)
        project.meta = fresh
    if force:
        # Флаг — разовый: его ставит wipe/«Перезапустить ноду», чтобы этот
        # прогон перерисовал всё. Если оставить его в meta, каждый следующий
        # ручной ▶ снова жёг бы деньги на полной перерисовке.
        fresh = dict(project.meta or {})
        fresh.pop("backgrounds_force_redraw", None)
        project.meta = fresh
    style_cache = (project.meta or {}).get("background_style")
    style_name = str(style_cache.get("name") or "") if isinstance(style_cache, dict) else ""
    failed = (project.meta or {}).get("background_render_failures") or {}
    failed_codes = failed.get("codes") if isinstance(failed, dict) else None
    await session.commit()
    logger.info(
        "[#{}] generate_backgrounds: нарисовано {}, готовых {} (force={}, стиль {})",
        project.id,
        rendered,
        already,
        force,
        style_name or "без стиля",
    )
    if failed_codes:
        logger.warning(
            "[#{}] generate_backgrounds: не перерисованы {} — провайдер отказал, "
            "старые PNG остались на месте; перезапусти шаг или нажми «Перерисовать этот фон» на карточке",
            project.id,
            ", ".join(str(c) for c in failed_codes),
        )
        errors = failed.get("errors") or {}
        reasons = "; ".join(f"{code}: {errors[code]}" for code in failed_codes[:2] if errors.get(code))
        raise BackgroundsGenerationError(
            "Фоны не завершены: " + ", ".join(str(c) for c in failed_codes)
            + (". Причины: " + reasons if reasons else "")
            + ". Успешные PNG сохранены; новое ручное ▶ повторит недостающие."
        )

    if partial:
        assert previous_status is not None
        project.status = previous_status
        await session.commit()
        return

    from app.services.db_v2 import count_live_frames

    frames_total = await count_live_frames(session, project.id)
    images_done = (
        await session.execute(
            select(func.count(Artifact.id)).where(
                Artifact.project_id == project.id,
                Artifact.kind == ArtifactKind.scene_image,
            )
        )
    ).scalar_one()
    if frames_total and images_done >= frames_total:
        project.status = ProjectStatus.images_ready
    else:
        project.status = ProjectStatus.backgrounds_ready
    await session.commit()
