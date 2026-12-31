"""Common batch recovery with explicit semantic units, never arbitrary prompt slicing.

Every chat caller can bind an adapter. DB frame/apply-ops calls get the built-in
UUID adapter; other contracts must provide their own render/validate/merge rules.
Control failures never enter recovery; other failures bisect semantic units.
"""
from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class BatchAdapter:
    units: list[Any]
    render: Callable[[list[Any], dict[str, Any]], dict[str, Any]]
    validate: Callable[[list[Any], Any], None]
    merge: Callable[[list[Any]], Any]
    checkpoint_dir: Path | None = None
    identity: str = ""
    max_depth: int = 8  # Compatibility only: subdivision stops at a singleton.


_adapter: ContextVar[BatchAdapter | None] = ContextVar("llm_batch_adapter", default=None)
_recovering: ContextVar[bool] = ContextVar("llm_batch_recovering", default=False)
_suppressed: ContextVar[bool] = ContextVar("llm_batch_suppressed", default=False)


@contextmanager
def use_batch_adapter(adapter: BatchAdapter) -> Iterator[None]:
    """Bind a semantic adapter for any LLM node without changing its prompt/model."""
    token = _adapter.set(adapter)
    try:
        yield
    finally:
        _adapter.reset(token)


@contextmanager
def suppress_batch_adapter() -> Iterator[None]:
    """Явно отключить JSON-адаптер на один вызов: ответ — свободный текст, не apply-ops."""
    token = _suppressed.set(True)
    try:
        yield
    finally:
        _suppressed.reset(token)


def _frame_adapter(kwargs: dict[str, Any]) -> BatchAdapter | None:
    from app.services.volume_batches import is_db_frames_path

    # A frame snapshot alone does not imply a per-frame output contract.
    if kwargs.get("xlsx_write_contract") != "apply_ops" and not kwargs.get("pack_kind"):
        return None
    paths = [Path(p) for p in kwargs.get("input_paths") or [] if is_db_frames_path(p)]
    if len(paths) != 1 or not paths[0].is_file():
        return None
    source = paths[0]
    data = json.loads(source.read_text(encoding="utf-8"))
    frames = data.get("frames") if isinstance(data, dict) else None
    if not isinstance(frames, list) or not frames:
        return None
    keys = [str(f.get("uuid") or f.get("frame_uuid") or "") for f in frames if isinstance(f, dict)]
    if len(keys) != len(frames) or any(not key for key in keys) or len(set(keys)) != len(keys):
        return None
    identity = hashlib.sha256(json.dumps({"input": data, "prompt": kwargs.get("prompt"),
        "accompanying": kwargs.get("accompanying"), "system": kwargs.get("system"),
        "model": kwargs.get("model"), "schema": str(kwargs.get("response_schema")),
        "reasoning_effort": kwargs.get("reasoning_effort")}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    directory = source.parent / "llm-length-batches" / identity

    def render(part: list[Any], original: dict[str, Any]) -> dict[str, Any]:
        subset = copy.deepcopy(data)
        subset["frames"] = part
        digest = hashlib.sha256(json.dumps(part, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"db_frames_{digest}.json"
        target.write_text(json.dumps(subset, ensure_ascii=False), encoding="utf-8")
        output = dict(original)
        output["input_paths"] = [target if Path(p) == source else p for p in original.get("input_paths") or []]
        output["accompanying"] = str(original.get("accompanying") or "") + (
            "\nТехническая пачка: обрабатывай только frame_uuid из приложенного db_frames. "
            "Верни ровно одну ops-запись на каждый UUID пачки; остальные данные — контекст."
        )
        output["auto_pack"] = False
        output["volume_complete"] = False
        return output

    def validate(part: list[Any], result: Any) -> None:
        payload = json.loads(result.text)
        if not isinstance(payload, dict) or not isinstance(payload.get("ops"), list):
            raise ValueError("LLM batch: expected JSON object with ops array")
        expected = [str(f.get("uuid") or f.get("frame_uuid")) for f in part]
        actual = [str(op.get("frame_uuid") or "") for op in payload["ops"] if isinstance(op, dict)]
        if len(actual) != len(payload["ops"]) or len(set(actual)) != len(actual) or set(actual) != set(expected):
            raise ValueError("LLM batch: missing, duplicate or foreign frame UUIDs")
        if any(not isinstance(op.get("fields"), dict) for op in payload["ops"]):
            raise ValueError("LLM batch: fields must be objects")

    def merge(results: list[Any]) -> Any:
        from app.services.gpt_api import GptChatResult, sum_usage
        merged: dict[str, Any] = {"ops": []}
        reports: list[str] = []
        for result in results:
            payload = json.loads(result.text)
            merged["ops"].extend(payload["ops"])
            for key, value in payload.items():
                if key == "ops":
                    continue
                if key == "report":
                    reports.append(str(value))
                elif key in merged and merged[key] != value:
                    raise ValueError(f"LLM batch: conflicting global output {key}")
                else:
                    merged[key] = value
        if reports:
            merged["report"] = "\n".join(reports)
        order = {uid: index for index, uid in enumerate(keys)}
        merged["ops"].sort(key=lambda op: order[op["frame_uuid"]])
        first = results[0]
        return GptChatResult(text=json.dumps(merged, ensure_ascii=False), model=first.model,
            served_model=first.served_model, finish_reason="adaptive_batches",
            usage=sum_usage(*(r.usage for r in results)), raw={"adaptive_batches": len(results)},
            response_id=first.response_id)

    return BatchAdapter(frames, render, validate, merge, directory, identity)


def batch_recovering() -> bool:
    return _recovering.get()


def batch_adapter(kwargs: dict[str, Any]) -> BatchAdapter | None:
    """Resolve only declared contracts; child validation belongs to recovery."""
    if _recovering.get() or _suppressed.get():
        return None
    return _adapter.get() or _frame_adapter(kwargs)


async def resume_known_batches(kwargs: dict[str, Any], invoke: Any) -> Any | None:
    """A persisted split tree resumes before paying for its failed parent again."""
    if _recovering.get():
        return None
    adapter = batch_adapter(kwargs)
    if adapter is None or adapter.checkpoint_dir is None:
        return None
    digest = hashlib.sha256(json.dumps({"identity": adapter.identity, "units": adapter.units},
        ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    if not (adapter.checkpoint_dir / f"result-{digest}.json").is_file():
        return None
    from app.services.gpt_api import GptApiError
    with use_batch_adapter(adapter):
        return await recover_batch_failure(GptApiError("resume known batch split", context={
            "error_kind": "provider_response_too_long", "retryable": False}), kwargs, invoke)


async def recover_length_error(error: BaseException, kwargs: dict[str, Any], invoke: Any) -> Any:
    """Compatibility alias for callers using the former length-only API."""
    return await recover_batch_failure(error, kwargs, invoke)


async def recover_batch_failure(error: BaseException, kwargs: dict[str, Any], invoke: Any) -> Any:
    from app.services.node_progress import adaptive_progress

    with adaptive_progress():
        return await _recover_batch_failure(error, kwargs, invoke)


async def _recover_batch_failure(error: BaseException, kwargs: dict[str, Any], invoke: Any) -> Any:
    """Bisect recoverable failures, retaining accepted children until resume."""
    from app.services.adaptive_batching import is_control_exception

    if _recovering.get() or is_control_exception(error):
        raise error
    adapter = _adapter.get() or _frame_adapter(kwargs)
    if adapter is None:
        # A scene/timeline adapter higher in the stack may still handle this.
        raise error
    from app.services.gpt_api import GptChatResult
    from app.services.node_progress import accepted_fraction

    results: list[Any] = []
    accepted_units = 0

    def accept(count: int) -> None:
        nonlocal accepted_units
        accepted_units += count
        accepted_fraction(accepted_units, len(adapter.units))

    token = _recovering.set(True)

    async def run(units: list[Any], already_failed: bool = False) -> None:
        digest = hashlib.sha256(json.dumps({"identity": adapter.identity, "units": units},
            ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
        path = adapter.checkpoint_dir / f"result-{digest}.json" if adapter.checkpoint_dir else None
        cached = json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None
        if cached is not None and cached.get("split") is True:
            # Old/corrupt singleton markers must never recurse to [] + [unit].
            if len(units) <= 1:
                raise error
            middle = len(units) // 2
            await run(units[:middle])
            await run(units[middle:])
            return
        try:
            if cached is not None:
                result = GptChatResult(**cached["result"])
                adapter.validate(units, result)
                results.append(result)
                accept(len(units))
                return
            if already_failed:
                raise error
            result = await invoke(**adapter.render(units, kwargs))
            adapter.validate(units, result)
        except Exception as exc:
            if is_control_exception(exc) or len(units) <= 1:
                raise
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('{"split":true}', encoding="utf-8")
            middle = len(units) // 2
            await run(units[:middle])
            await run(units[middle:])
            return
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"result": asdict(result)}, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        results.append(result)
        accept(len(units))

    try:
        if not adapter.units:
            raise error
        await run(list(adapter.units), True)
        merged = adapter.merge(results)
        adapter.validate(adapter.units, merged)
        return merged
    finally:
        _recovering.reset(token)
