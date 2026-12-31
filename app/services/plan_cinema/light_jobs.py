"""Background jobs for the two canvas-only light image nodes.

They are deliberately not ProjectStatus steps: the base Locations/Images
stages keep their own statuses and files, and lighting can be re-run without
touching them.  The graph's NodeRun still records running/done/failed.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from app.services.plan_cinema import light_images

ALLOWED_TYPES = frozenset({light_images.LOCATIONS_NODE_TYPE, light_images.FRAMES_NODE_TYPE})
_JOBS: dict[tuple[int, str], asyncio.Task[Any]] = {}


def is_running(project_id: int, node_key: str | None = None) -> bool:
    for (pid, key), task in _JOBS.items():
        if pid != int(project_id) or task.done():
            continue
        if node_key is None or key == str(node_key):
            return True
    return False


def live_node_keys(project_id: int) -> list[str]:
    return [
        key for (pid, key), task in _JOBS.items()
        if pid == int(project_id) and not task.done()
    ]


def _publish_event(run_id: int, *, node_key: str, node_type: str, old: str, new: str) -> Any:
    from app.services.event_bus import publish_node_event

    return publish_node_event(
        run_id,
        event_type="node_status_changed",
        node_key=node_key,
        payload={
            "node_type": node_type,
            "from": old,
            "to": new,
            "project_id": None,
        },
    )


async def prepare_node_run(session: Any, project: Any, node_key: str) -> Any:
    """queued → running for this canvas node, without moving Project.status."""
    from app.services.run_sync import prepare_node_for_step_start

    ok = await prepare_node_for_step_start(
        session,
        project,
        "canvas_light",
        node_key=node_key,
        strict=False,
        explicit_ui_start=True,
    )
    if not ok:
        raise RuntimeError("не удалось перевести ноду в состояние «выполняется»")
    await session.commit()
    return True


async def set_node_progress(project_id: int, node_key: str, done: int, total: int) -> None:
    """Best-effort N/total progress for a lights job's NodeRun.

    Writes the same ``meta.unit_progress`` shape as ordinary image nodes; the
    canvas uses it to treat the percent as tracked (and not as stale reset
    state).
    """
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import NodeRun, NodeRunStatus, Project
    from app.services.run_sync import _workflow_run_with_nodes

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        run = await _workflow_run_with_nodes(session, project_id)
        if run is None:
            return
        nr = (
            await session.execute(
                select(NodeRun).where(
                    NodeRun.workflow_run_id == run.id,
                    NodeRun.node_key == node_key,
                    NodeRun.status == NodeRunStatus.running,
                )
            )
        ).scalar_one_or_none()
        if nr is None:
            return
        total = max(1, int(total))
        done = max(0, min(total, int(done)))
        percent = min(99, max(0, round(100 * done / total)))
        started_at = nr.started_at.isoformat() if nr.started_at else None
        meta = dict(nr.meta or {})
        meta["unit_progress"] = {
            "done": done,
            "total": total,
            "progress": percent,
            "started_at": started_at,
            "complete": False,
            "scope": [int(project_id), started_at],
            "fractions": {},
            "batched": False,
        }
        nr.meta = meta
        nr.progress = percent
        nr.progress_text = f"Обработано: {done} из {total} ({percent}%)"
        nr.updated_at = datetime.utcnow()
        await session.commit()


async def finish_node_run(
    session: Any,
    project: Any,
    node_key: str,
    *,
    error: str | None = None,
) -> None:
    """Set the canvas NodeRun done/failed after the handler has finished."""
    from sqlalchemy import select

    from app.models import NodeRun, NodeRunStatus
    from app.services.canvas_graph import sync_run_snapshot_from_canvas_graph
    from app.services.node_status_machine import complete_node, fail_node, heal_failed_node_done
    from app.services.run_sync import _aggregate_workflow_run_status, _workflow_run_with_nodes

    try:
        await sync_run_snapshot_from_canvas_graph(session, project)
    except Exception:  # noqa: BLE001
        logger.debug("[#{}] light_nodes: canvas sync на финише не удался", project.id, exc_info=True)
    run = await _workflow_run_with_nodes(session, project.id)
    if run is None:
        return
    nr = (
        await session.execute(
            select(NodeRun).where(
                NodeRun.workflow_run_id == run.id,
                NodeRun.node_key == node_key,
            )
        )
    ).scalar_one_or_none()
    if nr is None:
        return
    old = nr.status.value
    if error is not None:
        if nr.status != NodeRunStatus.failed:
            fail_node(nr, error[:2000], project_id=project.id, initiator="worker")
        else:
            nr.error = error[:2000]
        nr.progress_text = "Ошибка"
    else:
        if nr.status == NodeRunStatus.failed:
            # Reconcile мог успеть пометить false-failed, пока картинки ещё
            # генерировались. Успешное завершение фонового job — истина.
            heal_failed_node_done(nr, project_id=project.id)
        elif nr.status != NodeRunStatus.done:
            complete_node(nr, project_id=project.id, initiator="worker")
        nr.progress = 100
        nr.progress_text = "Готово"
        nr.error = None
    nr.finished_at = nr.finished_at or datetime.now(UTC).replace(tzinfo=None)
    await session.flush()
    _aggregate_workflow_run_status(run, project)
    await session.flush()
    await session.commit()
    if nr.status.value != old:
        new = nr.status.value
        await _publish_event(run.id, node_key=node_key, node_type=nr.node_type, old=old, new=new)


async def _run_job(project_id: int, node_key: str, force: bool) -> None:
    from app.db import session_scope
    from app.models import Project

    key = (int(project_id), str(node_key))
    try:
        async with session_scope() as session:
            project = await session.get(Project, project_id)
            if project is None:
                return
            from app.services.vibecode_catalog import find_canvas_node

            node = find_canvas_node(project.meta, node_key=node_key)
            node_type = str((node or {}).get("type") or "")
            if node_type not in ALLOWED_TYPES:
                raise RuntimeError(f"Нода {node_key} не является нодой света")
            await prepare_node_run(session, project, node_key)
            # Heartbeat is the reconciler's liveness proof for every long
            # canvas node. These jobs are canvas-only (Project.status is not
            # moving), so without it reconcile marks a live node failed.
            from app.services.node_run_heartbeat import node_run_heartbeat

            async def report_progress(done: int, total: int) -> None:
                try:
                    await set_node_progress(int(project_id), node_key, done, total)
                except Exception:  # noqa: BLE001 — прогресс не должен ронять генерацию
                    logger.debug(
                        "[#{}] light_nodes {}: прогресс {}/{} не записан",
                        project_id,
                        node_key,
                        done,
                        total,
                        exc_info=True,
                    )

            async with node_run_heartbeat(int(project_id), node_key):
                try:
                    if node_type == light_images.LOCATIONS_NODE_TYPE:
                        result = await light_images.render_locations_light(
                            session,
                            project,
                            node_key=node_key,
                            force=force,
                            on_progress=report_progress,
                        )
                    else:
                        result = await light_images.render_frames_light(
                            session,
                            project,
                            node_key=node_key,
                            force=force,
                            on_progress=report_progress,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[#{}] light_nodes {}: {}", project_id, node_key, exc)
                    await finish_node_run(session, project, node_key, error=str(exc))
                    return
                await finish_node_run(session, project, node_key)
                logger.info(
                    "[#{}] light_nodes {}: {}",
                    project_id,
                    node_key,
                    result,
                )
    except asyncio.CancelledError:
        logger.info("[#{}] light_nodes {}: отменена", project_id, node_key)
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("[#{}] light_nodes {}: упала", project_id, node_key)
        try:
            async with session_scope() as session:
                from app.models import Project

                project = await session.get(Project, project_id)
                if project is not None:
                    await finish_node_run(session, project, node_key, error=str(exc))
        except Exception:  # noqa: BLE001
            logger.exception("[#{}] light_nodes {}: не смогла отметить failed", project_id, node_key)
    finally:
        _JOBS.pop(key, None)


def spawn_light_node_job(project_id: int, node_key: str, *, force: bool = False) -> asyncio.Task[Any] | None:
    key = (int(project_id), str(node_key))
    previous = _JOBS.get(key)
    if previous is not None and not previous.done():
        return None
    task = asyncio.create_task(
        _run_job(int(project_id), str(node_key), bool(force)),
        name=f"light-node-{project_id}-{node_key}",
    )
    _JOBS[key] = task
    return task


def cancel_all() -> None:
    for task in _JOBS.values():
        if not task.done():
            task.cancel()
    _JOBS.clear()


def cancel_project_light_jobs(project_id: int) -> list[str]:
    stopped: list[str] = []
    for (pid, key), task in list(_JOBS.items()):
        if pid != int(project_id) or task.done():
            continue
        task.cancel()
        stopped.append(key)
    return stopped


__all__ = [
    "ALLOWED_TYPES",
    "cancel_all",
    "cancel_project_light_jobs",
    "finish_node_run",
    "is_running",
    "live_node_keys",
    "prepare_node_run",
    "set_node_progress",
    "spawn_light_node_job",
]
