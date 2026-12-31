"""Stable, resizable concurrency pools for media generation in one worker process."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import wraps
from typing import Any, ParamSpec, TypeVar

_P = ParamSpec("_P")
_R = TypeVar("_R")


class MediaGenerationDisabledError(RuntimeError):
    """The project's media streams are set to zero."""


class MediaLimiter:
    """Resizing retains active holders; nested calls in the same task share a slot."""

    def __init__(self, size: int) -> None:
        self.size = size
        self._holders: dict[asyncio.Task[Any], int] = {}
        self._waiters: set[asyncio.Future[None]] = set()

    @property
    def busy(self) -> int:
        return len(self._holders)

    def resize(self, size: int) -> None:
        size = max(0, size)
        if size != self.size:
            self.size = size
            self._wake()

    def _wake(self) -> None:
        for waiter in tuple(self._waiters):
            if not waiter.done():
                waiter.set_result(None)

    async def acquire(self, refresh: Callable[[], Awaitable[int]] | None = None) -> None:
        task = asyncio.current_task()
        assert task is not None
        if task in self._holders:
            self._holders[task] += 1
            return
        while True:
            if refresh is not None:
                self.resize(await refresh())
            if self.size == 0:
                raise MediaGenerationDisabledError("Потоки медиа проекта: 0 — генерация отключена")
            if self.busy < self.size:
                self._holders[task] = 1
                return
            waiter = asyncio.get_running_loop().create_future()
            self._waiters.add(waiter)
            try:
                # Refresh project settings even while all existing calls are still running.
                await asyncio.wait_for(waiter, timeout=0.25 if refresh is not None else None)
            except TimeoutError:
                pass
            finally:
                self._waiters.discard(waiter)

    def release(self) -> None:
        task = asyncio.current_task()
        assert task is not None
        depth = self._holders[task]
        if depth > 1:
            self._holders[task] = depth - 1
        else:
            del self._holders[task]
            self._wake()

    async def __aenter__(self) -> None:
        await self.acquire()

    async def __aexit__(self, *_exc: Any) -> None:
        self.release()


def limit_project_media(fn: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
    """For adapters without a media_call wrapper; project_id is keyword-only."""
    @wraps(fn)
    async def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        from app.services.media_ledger import _accounting

        ctx_project, _ = _accounting()
        pid = kwargs.get("project_id")
        if pid is None:
            pid = ctx_project
        async with acquire_project_media_slot(pid if isinstance(pid, int) else None):
            return await fn(*args, **kwargs)
    return wrapped


_PROJECT_POOLS: dict[int, MediaLimiter] = {}


def project_media_busy(project_id: int) -> int:
    pool = _PROJECT_POOLS.get(project_id)
    return pool.busy if pool is not None else 0


async def _project_limit(project_id: int) -> int:
    from app.db import SessionLocal
    from app.models import Project
    from app.services.img_streams import get_img_streams

    # Close the read transaction before waiting or calling a network provider.
    async with SessionLocal() as session:
        project = await session.get(Project, project_id)
        return get_img_streams(project)


@asynccontextmanager
async def acquire_project_media_slot(project_id: int | None) -> AsyncIterator[None]:
    if project_id is None:
        yield
        return
    pool = _PROJECT_POOLS.setdefault(project_id, MediaLimiter(1))
    await pool.acquire(lambda: _project_limit(project_id))
    try:
        yield
    finally:
        pool.release()
