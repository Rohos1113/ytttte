"""Atomic publication for the opt-in, style-free camera prompt variant."""

from __future__ import annotations

import copy
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.models import Entity, Frame
from app.services.plan_cinema import apply, image_prompts_v2


async def run_prompts_v2(
    session: Any, project: Any, *, node_key: str, scene_numbers: list[int] | None = None,
) -> Any:
    # The compiler never calls a provider: accepted camera data is not a question
    # for another model, and prompt/style settings must not change its facts.
    from app.services.plan_cinema.nodes import _BY_KIND, NodeResult, _read_master
    from app.services.plan_cinema.scene_scope import select_scenes

    template = _read_master(project, node_key, _BY_KIND["prompts_v2"])
    scenes = select_scenes(await apply.load_scenes(session, project), scene_numbers)
    if not scenes:
        raise RuntimeError("Промты картинок · камера: нет сцен")
    characters = await apply.load_characters(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    result = image_prompts_v2.build_project(scenes, characters, backgrounds, template)
    if not result["entries"] or not sum(result["counts"].values()):
        raise RuntimeError("Промты картинок · камера: нет активных шотов")

    # Keep the previous publication for rollback without modifying raw shot data.
    previous = {
        str(scene.uuid): {
            "image_prompt": scene.image_prompt,
            "кадры": copy.deepcopy((scene.attrs or {}).get("кадры", [])),
        }
        for scene in scenes
    }
    report_name = f"image_prompts_v2_report_{uuid.uuid4().hex}.json"
    report = {**result, "previous": previous, "published": False, "node_key": node_key}
    report_path = apply.save_artifact(project, node_key, report_name, report)
    try:
        # Refresh and lock the same source rows before publication. This also
        # avoids overwriting edits performed while the source was being read.
        for model in (Frame, Entity):
            statement = select(model).where(model.project_id == project.id)
            if model is Frame and scene_numbers is not None:
                statement = statement.where(Frame.uuid.in_([scene.uuid for scene in scenes]))
            await session.execute(statement.execution_options(populate_existing=True).with_for_update())
        current_scenes = select_scenes(await apply.load_scenes(session, project), scene_numbers)
        current_characters = await apply.load_characters(session, project)
        current_backgrounds = await apply.load_backgrounds(session, project)
        current_key = image_prompts_v2.fingerprint_sources(
            current_scenes, current_characters, current_backgrounds, template
        )
        if current_key != result["source_fingerprint"]:
            raise RuntimeError("Исходные шоты, камера или фон изменились; повтори сборку")
        current = {str(scene.uuid): scene for scene in current_scenes}
        for entry in result["entries"]:
            scene = current[entry["scene_uuid"]]
            cards = entry["cards"]
            scene.image_prompt = str(cards[0].get("промт_картинки") or "") if cards else ""
            await apply.write_scene_attrs(session, project, entry["scene_uuid"], {"кадры": cards})
        # All statuses, including explicit refusal, are published together.
        # No stale legacy prompt may render an unsupported card after this run.
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    report["published"] = True
    apply.save_artifact(project, node_key, report_name, report)
    counts = result["counts"]
    if counts["blocked"]:
        raise RuntimeError(
            "Промты картинок · камера: сборка требует исправления входов: "
            f"готово {counts['ready']}, заблокировано {counts['blocked']}, "
            f"пропущено {counts['skipped']}. Отчёт: {report_path}"
        )
    return NodeResult(
        reply_text=(
            "Промты картинок по камере, без стиля: "
            f"готово {counts['ready']}, пропущено {counts['skipped']}; "
            "начало и конец отдельно, внешность прямым кодом; вызовов модели 0"
        ),
        output_paths=[Path(report_path)],
    )
