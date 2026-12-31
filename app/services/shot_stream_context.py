"""Opt-in, task-local journals for per-scene shot SSE calls."""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import uuid4

_folder: ContextVar[Path | None] = ContextVar("shot_stream_folder", default=None)
_strict: ContextVar[bool] = ContextVar("shot_stream_strict", default=True)


@contextmanager
def shotstream(path: str | Path, *, strict: bool = True):
    """Enable strict SSE and durable drafts for calls in this task only.

    ``strict=False`` — только включить SSE-транспорт (длинный ответ не рвётся
    прокси по таймауту), без требования терминального ``[DONE]`` и журнала:
    для текстовых нод, где обрыв потока допустим и хвост спасается.
    """
    folder_token = _folder.set(Path(path))
    strict_token = _strict.set(bool(strict))
    try:
        yield
    finally:
        _strict.reset(strict_token)
        _folder.reset(folder_token)


shot_stream = shotstream


def shot_stream_path() -> Path | None:
    return _folder.get()


def shot_stream_strict() -> bool:
    return _strict.get()


class ShotStreamJournal:
    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.prefix = folder / f"attempt-{uuid4().hex}"
        self.raw = self.prefix.with_suffix(".sse").open("x", encoding="utf-8")
        self.content = self.prefix.with_suffix(".txt").open("x", encoding="utf-8")
        self.metadata = self.prefix.with_suffix(".json")
        self.state: dict[str, Any] = {
            "complete": False, "completion_scope": "transport", "lines": 0, "chars": 0,
            "raw_path": str(self.prefix.with_suffix(".sse")),
            "text_path": str(self.prefix.with_suffix(".txt")),
        }
        self.update()

    def update(self, **values):
        self.state.update(values)
        with self.metadata.open("w", encoding="utf-8") as handle:
            json.dump(self.state, handle, ensure_ascii=False)
            handle.flush()

    def append(self, line: str, text: str):
        self.raw.write(line + "\n")
        self.raw.flush()
        self.content.seek(0)
        self.content.write(text)
        self.content.truncate()
        self.content.flush()
        self.update(lines=self.state["lines"] + 1, chars=len(text))

    def close(self):
        self.raw.close()
        self.content.close()
