"""Параллельный запуск нод: несколько нод одного проекта одновременно.

`Project.status` — курсор линейного конвейера, один на проект: воркер берёт
проект целиком и второй узел того же проекта не запускает. Но ноды группы
«кино по плану» (`plan_cinema`) исполняются функцией
`run_plan_cinema_node(session, project, node_key=..., slot_idx=...)`, которая
сама по себе от `Project.status` не зависит — ей нужен только ключ ноды.

Здесь они и запускаются как отдельные задачи: идентичность — пара
(project_id, node_key), `Project.status` не трогается, источник правды о
состоянии ноды — её NodeRun (плюс пульс `node_run_heartbeat`). Общий бюджет
слотов один на студию: `worker_max_parallel()` делится между продвижениями
проектов и нодами, чтобы «Параллель проектов» означала ровно столько
одновременных работ, сколько выбрано.
"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

#: (project_id, node_key) → живая задача ноды.
_JOBS: dict[tuple[int, str], asyncio.Task[Any]] = {}

#: Мета-секция проекта: слияние `meta` двух нод одного проекта не должно
#: терять правки друг друга (обе читают и пишут один JSON).
_META_LOCKS: dict[int, asyncio.Lock] = {}


def project_meta_lock(project_id: int) -> asyncio.Lock:
    """Замок на короткое слияние `Project.meta` внутри процесса."""
    lock = _META_LOCKS.get(int(project_id))
    if lock is None:
        lock = asyncio.Lock()
        _META_LOCKS[int(project_id)] = lock
    return lock


def is_node_job_live(project_id: int, node_key: str) -> bool:
    task = _JOBS.get((int(project_id), str(node_key)))
    return task is not None and not task.done()


def project_has_live_jobs(project_id: int) -> bool:
    return any(
        pid == int(project_id) and not task.done() for (pid, _key), task in _JOBS.items()
    )


def live_node_keys(project_id: int) -> list[str]:
    return [
        key
        for (pid, key), task in _JOBS.items()
        if pid == int(project_id) and not task.done()
    ]


def active_node_jobs() -> int:
    """Сколько нод идёт прямо сейчас в этом процессе."""
    return sum(1 for task in _JOBS.values() if not task.done())


def live_step_owner(project_id: int, status: Any) -> str | None:
    """Node key of the live step-node job that owns ``status``, if any.

    A parallel ``img``/``video``/... node job sets Project.status to its running
    status and executes the step handler itself. The worker must not start the
    same handler a second time just because it also sees that status.
    """
    active = _PROJECT_ACTIVE.get(int(project_id)) or {}
    for node_key, owned in active.items():
        if owned == status and is_node_job_live(project_id, node_key):
            return str(node_key)
    return None


def node_slots_free() -> int:
    """Свободные слоты общего бюджета: проекты и ноды делят один лимит."""
    from app.services.gen_queue import worker_max_parallel
    from app.services.step_cancel import active_advance_count

    return max(0, int(worker_max_parallel()) - int(active_advance_count()) - active_node_jobs())


def cancel_node_job(project_id: int, node_key: str) -> bool:
    task = _JOBS.get((int(project_id), str(node_key)))
    if task is not None and not task.done():
        task.cancel()
        return True
    return False


def cancel_project_node_jobs(project_id: int) -> list[str]:
    """⏹ проекта гасит и параллельные ноды: это одна и та же работа."""
    stopped: list[str] = []
    for key in live_node_keys(project_id):
        if cancel_node_job(project_id, key):
            stopped.append(key)
    return stopped


def clear_all() -> None:
    for task in _JOBS.values():
        if not task.done():
            task.cancel()
    _JOBS.clear()
    _META_LOCKS.clear()


async def _mark_node_failed(project_id: int, node_key: str, error: BaseException) -> None:
    """Красная нода вместо «вечно выполняется» после падения задачи.

    Падение одной ноды не должно трогать соседнюю: `fail_node` работает со
    строкой NodeRun этой ноды, а не с `Project.status` (как проектное
    `mark_running_node_failed`).
    """
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import NodeRun, WorkflowRun
    from app.services.node_status_machine import fail_node

    try:
        async with session_scope() as session:
            run_id = await session.scalar(
                select(WorkflowRun.id)
                .where(WorkflowRun.project_id == project_id)
                .order_by(WorkflowRun.id.desc())
                .limit(1)
            )
            if run_id is None:
                return
            nr = await session.scalar(
                select(NodeRun).where(
                    NodeRun.workflow_run_id == run_id, NodeRun.node_key == node_key
                )
            )
            if nr is None or nr.status.value not in {"running", "queued"}:
                return
            fail_node(
                nr,
                f"{type(error).__name__}: {error}"[:2000],
                project_id=project_id,
                initiator="node_job",
            )
            await session.commit()
    except Exception:  # noqa: BLE001 — падение разметки не должно съедать журнал
        logger.warning("[#{}] node_jobs: не удалось пометить {} failed", project_id, node_key, exc_info=True)


#: Шаги, которые можно гонять как отдельную ноду проекта параллельно с другой.
#: Только обработчики, которые не зависят от того, что `Project.status` равен
#: именно их running-статусу: на входе статус выставляем сами, на выходе
#: возвращаем тот, что принадлежит соседней живой ноде.
_STEP_HANDLERS: dict[str, tuple[str, str]] = {
    "img": ("app.orchestrator.steps.generate_images", "run"),
    "video": ("app.orchestrator.steps.generate_videos", "run"),
    "hero": ("app.orchestrator.steps.generate_hero", "run"),
    "items": ("app.orchestrator.steps.generate_items", "run"),
    "loc": ("app.orchestrator.steps.generate_locations", "run"),
    "bg": ("app.orchestrator.steps.generate_backgrounds", "run"),
    "audio": ("app.orchestrator.steps.generate_audio", "run"),
    "music": ("app.orchestrator.steps.generate_music", "run"),
}

#: Кто сейчас владеет `Project.status`: project_id → {node_key: running_status}.
_PROJECT_ACTIVE: dict[int, dict[str, Any]] = {}


def _owning_status(project_id: int) -> Any:
    """Статус, который должен остаться у проекта после ухода этой ноды."""
    active = _PROJECT_ACTIVE.get(int(project_id)) or {}
    values = list(active.values())
    return values[-1] if values else None


def supports_parallel_step(step_code: str) -> bool:
    return str(step_code or "") in _STEP_HANDLERS


async def _run_step_node(
    project_id: int, step_code: str, node_key: str, *, force_wipe: bool = False
) -> None:
    """Шаг-нода (картинки, видео, персонажи…) параллельно с другой работой проекта."""
    import importlib

    from app.db import commit_with_retry, session_scope
    from app.models import Project
    from app.orchestrator.pipeline_steps import step_by_code
    from app.services.event_bus import publish_project_event
    from app.services.run_sync import complete_active_node_for_step, prepare_node_for_step_start
    from app.services.step_billing import step_billing

    step = step_by_code(step_code)
    if step is None:
        logger.warning("[#{}] node_jobs: неизвестный шаг {}", project_id, step_code)
        return
    module_name, fn_name = _STEP_HANDLERS[step_code]
    try:
        async with session_scope() as session:
            project = await session.get(Project, project_id)
            if project is None:
                return
            prev_status = step.running_status
            if force_wipe:
                from app.services.reset_step import clear_step_outputs_for_rerun

                async with project_meta_lock(project_id):
                    await clear_step_outputs_for_rerun(
                        session, project, step_code, force_wipe=True
                    )
            async with project_meta_lock(project_id):
                _PROJECT_ACTIVE.setdefault(int(project_id), {})[node_key] = prev_status
                project.status = prev_status
                await session.flush()
            await commit_with_retry(session)
            try:
                await prepare_node_for_step_start(
                    session,
                    project,
                    step_code,
                    node_key=node_key,
                    strict=False,
                    explicit_ui_start=True,
                )
                await commit_with_retry(session)
            except Exception:  # noqa: BLE001 — разметка не должна мешать самой ноде
                logger.debug(
                    "[#{}] node_jobs {}: prepare NodeRun failed", project_id, node_key, exc_info=True
                )
            handler = getattr(importlib.import_module(module_name), fn_name)
            async with step_billing(project, step_code, node_key=node_key):
                await handler(session, project, None)
            async with project_meta_lock(project_id):
                owner = _owning_status(project_id)
                if owner is not None and owner is not project.status:
                    project.status = owner
                else:
                    project.status = step.ready_status
                await session.flush()
            try:
                await complete_active_node_for_step(
                    session,
                    project,
                    prev_status=prev_status,
                    new_status=project.status,
                )
            except Exception:  # noqa: BLE001
                logger.debug("[#{}] node_jobs {}: complete NodeRun failed", project_id, node_key,
                             exc_info=True)
            await commit_with_retry(session)
        logger.info("[#{}] node_jobs: нода {} ({}) завершена", project_id, node_key, step_code)
    except asyncio.CancelledError:
        logger.info("[#{}] node_jobs: нода {} отменена", project_id, node_key)
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("[#{}] node_jobs: нода {} ({}) упала", project_id, node_key, step_code)
        await _mark_node_failed(project_id, node_key, exc)
    finally:
        _PROJECT_ACTIVE.get(int(project_id), {}).pop(str(node_key), None)
        _JOBS.pop((int(project_id), str(node_key)), None)
        try:
            await publish_project_event(
                project_id,
                event_type="project_updated",
                payload={"node_key": node_key, "node_job": "finished"},
            )
        except Exception:  # noqa: BLE001
            logger.debug("[#{}] node_jobs: событие не отправлено", project_id)


async def _run_excel_node(project_id: int, node_key: str) -> None:
    from app.db import commit_with_retry, session_scope
    from app.models import Project
    from app.services.event_bus import publish_project_event
    from app.services.plan_cinema.nodes import run_plan_cinema_node
    from app.services.run_sync import prepare_node_for_step_start

    try:
        async with session_scope() as session:
            project = await session.get(Project, project_id)
            if project is None:
                return
            # A parallel re-run does not pass through start_step, so a completed
            # key from the previous run would remain in meta. run_sync would then
            # heal the new NodeRun to done while this job is still generating.
            from sqlalchemy.orm.attributes import flag_modified

            meta = dict(project.meta or {})
            keys = [str(k) for k in (meta.get("excel_gpt_completed_keys") or [])]
            if str(node_key) in keys:
                meta["excel_gpt_completed_keys"] = [k for k in keys if k != str(node_key)]
                project.meta = meta
                flag_modified(project, "meta")
                logger.info(
                    "[#{}] node_jobs: {} снят из excel_gpt_completed_keys перед новым запуском",
                    project_id, node_key,
                )
                await session.flush()
            # NodeRun → running: канвас и чат видят эту ноду как идущую.
            try:
                await prepare_node_for_step_start(
                    session,
                    project,
                    "excel_gpt",
                    node_key=node_key,
                    strict=False,
                    explicit_ui_start=True,
                )
                await commit_with_retry(session)
            except Exception:  # noqa: BLE001 — разметка не должна мешать самой ноде
                logger.debug(
                    "[#{}] node_jobs {}: prepare NodeRun failed", project_id, node_key, exc_info=True
                )
            # Слот 1 — тот же, в который these ноды ставит start_step
            # (переполнение сериализуется сюда, см. project_steps).
            await run_plan_cinema_node(session, project, node_key=node_key, slot_idx=1)
            await commit_with_retry(session)
        logger.info("[#{}] node_jobs: нода {} завершена", project_id, node_key)
    except asyncio.CancelledError:
        logger.info("[#{}] node_jobs: нода {} отменена", project_id, node_key)
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("[#{}] node_jobs: нода {} упала", project_id, node_key)
        await _mark_node_failed(project_id, node_key, exc)
    finally:
        _JOBS.pop((int(project_id), str(node_key)), None)
        try:
            await publish_project_event(
                project_id,
                event_type="project_updated",
                payload={"node_key": node_key, "node_job": "finished"},
            )
        except Exception:  # noqa: BLE001
            logger.debug("[#{}] node_jobs: событие не отправлено", project_id)


def spawn_excel_node_job(project_id: int, node_key: str) -> asyncio.Task[Any]:
    """Запустить ноду «кино по плану» параллельно с уже идущей работой проекта."""
    key = (int(project_id), str(node_key))
    prev = _JOBS.get(key)
    if prev is not None and not prev.done():
        return prev
    task = asyncio.create_task(
        _run_excel_node(int(project_id), str(node_key)),
        name=f"node-job-{project_id}-{node_key}",
    )
    _JOBS[key] = task
    logger.info(
        "[#{}] node_jobs: старт ноды {} (активных нод {})",
        project_id,
        node_key,
        active_node_jobs(),
    )
    return task


def spawn_step_node_job(
    project_id: int, step_code: str, node_key: str, *, force_wipe: bool = False
) -> asyncio.Task[Any]:
    """Запустить шаг-ноду (картинки/видео/…) параллельно с другой работой проекта."""
    key = (int(project_id), str(node_key))
    prev = _JOBS.get(key)
    if prev is not None and not prev.done():
        return prev
    task = asyncio.create_task(
        _run_step_node(int(project_id), str(step_code), str(node_key), force_wipe=force_wipe),
        name=f"node-job-{project_id}-{node_key}",
    )
    _JOBS[key] = task
    logger.info(
        "[#{}] node_jobs: старт шага {} ноды {} (активных нод {})",
        project_id,
        step_code,
        node_key,
        active_node_jobs(),
    )
    return task
