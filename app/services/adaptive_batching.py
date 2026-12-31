"""Shared semantic batching: rejected portions are halved down to one unit.

Callers own units, validation and schema-aware merging. Accepted children persist
before the next request so a resumed call never regenerates them. Cancellation,
budget/authentication failures and content filters remain terminal controls.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, TypeVar

Unit = TypeVar("Unit")
Result = TypeVar("Result")


def output_too_long(exc: BaseException) -> bool:
    """Wrapped operator errors retain their cause; never infer from generic text."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        context = getattr(current, "context", {})
        if isinstance(context, dict) and context.get("error_kind") == "provider_response_too_long":
            return True
        current = current.__cause__
    return False


def is_control_exception(exc: BaseException) -> bool:
    """Do not turn an explicit stop or unavailable paid access into more calls."""
    import asyncio

    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
            return True
        if type(current).__name__ in {
            "StepCancelledError", "BudgetExhausted", "BudgetExceeded", "BudgetError", "PaidCallBlocked",
        }:
            return True
        context = getattr(current, "context", {})
        if isinstance(context, dict):
            if context.get("error_kind") in {
                "provider_content_filter", "no_key", "budget", "budget_exhausted",
                "auth", "authentication", "unauthorized", "forbidden", "paid_call_blocked",
            } or context.get("status_code") in {401, 402, 403}:
                return True
            if str(context.get("provider_code") or "") in {"401", "402", "403"}:
                return True
        if getattr(current, "status_code", None) in {401, 403}:
            return True
        current = current.__cause__ or current.__context__
    return False


async def adaptive_ordered_batches(
    units: Sequence[Unit],
    *,
    call: Callable[[list[Unit], list[Result]], Awaitable[Result]],
    checkpoint_dir: Path | None = None,
    identity: Any = None,
    max_depth: int = 8,
    initial_oversize: bool = False,
    max_batch_size: int | None = None,
) -> list[Result]:
    from app.services.node_progress import adaptive_progress

    with adaptive_progress():
        return await _adaptive_ordered_batches(
            units, call=call, checkpoint_dir=checkpoint_dir, identity=identity,
            max_depth=max_depth, initial_oversize=initial_oversize, max_batch_size=max_batch_size,
        )


async def _adaptive_ordered_batches(
    units: Sequence[Unit],
    *,
    call: Callable[[list[Unit], list[Result]], Awaitable[Result]],
    checkpoint_dir: Path | None = None,
    identity: Any = None,
    max_depth: int = 8,
    initial_oversize: bool = False,
    max_batch_size: int | None = None,
) -> list[Result]:
    """Bisect complete logical units, preserving order and prior accepted results.

    The adapter must validate its result inside ``call`` and merge final children
    against its full schema. No partial result is returned on any failed leaf.
    """
    if not units:
        raise ValueError("Adaptive batching requires at least one semantic unit")
    if max_batch_size is not None and (type(max_batch_size) is not int or max_batch_size < 1):
        raise ValueError("max_batch_size must be a positive integer")
    from app.services.node_progress import accepted_fraction

    completed: list[Result] = []
    accepted_units = 0

    def accept(count: int) -> None:
        nonlocal accepted_units
        accepted_units += count
        accepted_fraction(accepted_units, len(units))

    async def run(part: list[Unit], depth: int, split_first: bool = False) -> None:
        digest = hashlib.sha256(json.dumps(
            {"identity": identity, "units": part, "prior": completed},
            ensure_ascii=False, sort_keys=True, default=str,
        ).encode()).hexdigest()
        path = checkpoint_dir / f"{digest}.json" if checkpoint_dir else None
        if path and path.is_file():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved.get("complete") is True:
                completed.append(saved["result"])
                accept(len(part))
                return
            split_first = split_first or saved.get("split") is True
        if max_batch_size is not None and len(part) > max_batch_size:
            # Planned portions are not rejected model answers. Keep one ordered
            # accumulator and checkpoint lookup so accepted state survives resume.
            for start in range(0, len(part), max_batch_size):
                await run(part[start:start + max_batch_size], depth)
            return
        try:
            if split_first and len(part) > 1:
                raise _SplitRequired()
            result = await call(part, list(completed))
        except Exception as exc:
            if is_control_exception(exc):
                raise
            if len(part) <= 1:
                raise RuntimeError(
                    "LLM: минимальная логическая пачка не принята; "
                    "сохранённые пачки оставлены для продолжения: " + str(exc)
                ) from exc
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('{"split": true}', encoding="utf-8")
            from app.services.adaptive_llm_batches import split_in_half

            left, right = split_in_half(part)
            from loguru import logger

            logger.warning("LLM batch rejected: {} units → {} + {}; depth={}; reason={}",
                           len(part), len(left), len(right), depth + 1, str(exc)[:300])
            await run(left, depth + 1)
            await run(right, depth + 1)
            return
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"complete": True, "result": result},
                                           ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        completed.append(result)
        accept(len(part))

    await run(list(units), 0, initial_oversize)
    return completed


class _SplitRequired(Exception):
    """An already-failed parent must not be sent a second time."""
