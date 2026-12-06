"""Пульс NodeRun: пока обработчик работает, его строка не выглядит осиротевшей.

Реконсайлеры (`run_sync._reconcile_stale_node_runs`) считают running-строку
осиротевшей, если проект не «живой»: in-process задача пуста и step-lease не
виден. Второй процесс студии (или собственный startup-maintenance, поднятый
позже) lease не видит и красит живую ноду в failed — снаружи это «прервано:
рабочий процесс не активен» на ровном месте.

Пульс — файл с mtime в `data/node_heartbeat/`, а не строка в SQLite: обработчик
ноды держит открытую сессию всё время вызова модели, и запись из той же
сессионной области падает на блокировке (`database is locked`). Файл пишется
без блокировок, читается реконсайлером одним `stat`.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from loguru import logger

INTERVAL_S = 10.0
FRESH_S = 120.0


def _heartbeat_path(project_id: int, node_key: str) -> Path:
    from app.settings import settings

    safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(node_key))
    return Path(str(settings.data_dir)) / "node_heartbeat" / f"{int(project_id)}_{safe}.beat"


def mark_alive(project_id: int, node_key: str) -> None:
    """Отметить пульс (создать файл или обновить mtime)."""
    path = _heartbeat_path(project_id, node_key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            os.utime(path, None)
        else:
            path.write_text("1", encoding="utf-8")
    except OSError:
        logger.debug("[#{}] node heartbeat {}: файл не записан", project_id, node_key)


def is_fresh(project_id: int, node_key: str, *, fresh_s: float = FRESH_S) -> bool:
    """Был ли пульс этой ноды недавно."""
    path = _heartbeat_path(project_id, node_key)
    try:
        return path.is_file() and (time.time() - path.stat().st_mtime) < fresh_s
    except OSError:
        return False


@asynccontextmanager
async def node_run_heartbeat(project_id: int, node_key: str) -> AsyncIterator[None]:
    """Держать файл-пульс свежим, пока идёт обработчик."""

    async def loop() -> None:
        while True:
            mark_alive(project_id, node_key)
            await asyncio.sleep(INTERVAL_S)

    mark_alive(project_id, node_key)
    task = asyncio.create_task(loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
