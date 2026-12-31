"""Keep opt-in shot prompts out of the legacy scene/K1 paid queue."""

from __future__ import annotations

from typing import Any

from app.models import FrameStatus, ProjectStatus


def v2_project(frames: list[Any]) -> bool:
    cards = [
        card
        for frame in frames
        for card in (frame.attrs or {}).get("кадры", [])
        if isinstance(card, dict) and card.get("активен") is not False
    ]
    selected = [card for card in cards if "image_prompt" in card]
    if selected and len(selected) != len(cards):
        raise RuntimeError("Смешаны старые и новые промпты шотов; повтори полную сборку v2")
    return bool(selected)


async def render_v2_project(session: Any, project: Any, frames: list[Any]) -> None:
    from app.services.plan_cinema import shots_render
    from app.services.plan_cinema.scene_scope import selected_scene_numbers
    from app.services.step_cancel import raise_if_cancelled

    partial = selected_scene_numbers(project) is not None
    previous_status = None
    if partial:
        raw_status = (project.meta or {}).get("plan_cinema_scene_scope", {}).get("previous_status")
        try:
            previous_status = ProjectStatus(raw_status)
        except (ValueError, TypeError) as exc:
            raise ValueError("Частичный запуск картинок требует previous_status области запуска") from exc
        if previous_status is ProjectStatus.generating_images:
            raise ValueError("previous_status частичного запуска не может быть generating_images")

    active = [
        card
        for frame in frames
        for card in (frame.attrs or {}).get("кадры", [])
        if isinstance(card, dict) and card.get("активен") is not False
    ]
    blocked = [
        str(card.get("id"))
        for card in active
        if (card.get("image_prompt") or {}).get("status") not in {"ready", "skipped_unsupported_layout"}
    ]
    if blocked:
        raise RuntimeError(f"Промпты v2 заблокированы: {blocked}; платная генерация не запущена")
    await shots_render.render_v2_ordered(session, project, frames)
    await session.commit()
    raise_if_cancelled(project.id)
    failures = (project.meta or {}).get("shot_render_failures") or {}
    failed_codes = set(failures.get("codes") or []) | set(failures.get("errors") or {})
    required = [card for card in active if (card.get("image_prompt") or {}).get("status") == "ready"]
    missing = [
        str(card["id"])
        for card in required
        if str(card["id"]) in failed_codes or not shots_render.shot_path(project, str(card["id"])).is_file()
    ]
    for card in required:
        if not isinstance((card.get("image_prompt") or {}).get("end"), dict):
            continue
        end_id = shots_render.end_shot_id(str(card["id"]))
        if end_id in failed_codes or not shots_render.shot_path(project, end_id).is_file():
            missing.append(end_id)
    if missing:
        raise RuntimeError(f"Изображения v2 не готовы: {missing}; legacy очередь запрещена")
    await session.refresh(project)
    if project.status is not ProjectStatus.generating_images:
        return
    for frame in frames:
        frame.status = FrameStatus.image_generated
    project.status = previous_status if partial else ProjectStatus.images_ready
    await session.flush()
