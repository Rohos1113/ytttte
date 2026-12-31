"""Legacy adapters halve every rejected batch and retain accepted UUIDs."""
import json
from types import SimpleNamespace

import pytest

from app.services import apply_ops_batches as batches
from app.services.gpt_api import GptApiError
from app.services.gpt_operator_client import OperatorApiResult
from app.services.scene_design import runner


@pytest.mark.parametrize("kadry", [False, True])
@pytest.mark.asyncio
async def test_recursive_to_singletons_and_never_repeat_accepted(tmp_path, monkeypatch, kadry):
    calls = []
    applied = []

    async def fake(**kwargs):
        frames = json.loads(kwargs["input_paths"][0].read_text(encoding="utf-8"))["frames"]
        ids = [fr["uuid"] for fr in frames]
        calls.append(ids)
        if len(ids) == 17:
            ids = ids[:1]  # accepted item must never be sent again
        elif len(ids) > 1:
            raise ValueError("invalid JSON / refusal / validation")
        return OperatorApiResult(reply_text="ok", output_paths=[], apply_ops={
            "ops": [{"frame_uuid": uid, "fields": {"main_action": "x"}} for uid in ids],
        })

    async def apply(payload):
        applied.extend(op["frame_uuid"] for op in payload["ops"])

    monkeypatch.setattr(batches, "run_operator_api", fake)
    monkeypatch.setattr(batches, "frames_per_batch", lambda **kw: 17)
    frames = [{"uuid": f"{i:024d}", "voiceover_text": "vo"} for i in range(17)]
    result = await batches.run_apply_ops_batched(
        project_dir=tmp_path, node_key="test", role="excel_gpt", output_mode="project_file",
        prompt="p", accompanying="", db_ctx={"frames": frames}, ctx_path=tmp_path / "db_frames.json",
        project_id=1, dense=False, apply_fn=apply, kadry=kadry,
    )
    assert len(result.apply_ops["ops"]) == 17
    assert len(applied) == len(set(applied)) == 17
    assert calls[0] == [fr["uuid"] for fr in frames]
    assert all(frames[0]["uuid"] not in part for part in calls[1:])
    assert max(map(len, calls[1:])) == 8
    assert len(calls) == 31


@pytest.mark.parametrize("kadry", [False, True])
@pytest.mark.parametrize("kind", ["provider_content_filter", "auth", "no_key"])
@pytest.mark.asyncio
async def test_control_error_never_splits(tmp_path, monkeypatch, kadry, kind):
    calls = []

    async def fake(**kwargs):
        calls.append(kwargs)
        raise GptApiError("blocked", context={"error_kind": kind})

    monkeypatch.setattr(batches, "run_operator_api", fake)
    with pytest.raises(GptApiError):
        await batches.run_apply_ops_batched(
            project_dir=tmp_path, node_key="test", role="excel_gpt", output_mode="project_file",
            prompt="p", accompanying="", db_ctx={"frames": [
                {"uuid": str(i), "voiceover_text": "vo"} for i in range(2)
            ]}, ctx_path=tmp_path / "db_frames.json", project_id=1, dense=False, kadry=kadry,
        )
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_scene_rejects_split_beyond_old_depth_and_stop_singleton(tmp_path, monkeypatch):
    from app.services.scene_design import agent_chunks as chunks
    from app.services.scene_design import context_builder

    frames = [SimpleNamespace(uuid=str(i), number=i, voiceover_text="vo") for i in range(16)]
    project = SimpleNamespace(id=1, data_dir=tmp_path, meta={})
    calls = []

    def context(project, part, **kwargs):
        return str(len(part))

    async def fake(project, name, ctx, **kwargs):
        size = int(ctx.split()[0])
        calls.append(size)
        if size > 1:
            raise ValueError("bad JSON")
        return {"scenes": [{"accepted": True}]}

    monkeypatch.setattr(context_builder, "build_shared_context", context)
    monkeypatch.setattr(runner, "_run_one_agent", fake)
    monkeypatch.setattr(runner.settings, "scene_design_agent_chunk_frames", 0)
    monkeypatch.setattr(chunks, "merge_agent_slices", lambda name, parts, **kw: {
        "scenes": [item for part in parts for item in part["scenes"]],
    })
    result = await runner._run_one_agent_adaptive(
        project, "action", frames=frames, full_frames=frames, slice_extras=[], action_scenes=None, timeout=1,
    )
    assert len(result["scenes"]) == 16
    assert len(calls) == 31
    assert calls.count(1) == 16


@pytest.mark.asyncio
async def test_assembler_splits_small_initial_batch(tmp_path, monkeypatch):
    from app.models import Frame
    from app.services.scene_design import assemble_chunks as chunks

    frames = [Frame(uuid=str(i), number=i, voiceover_text="vo") for i in range(8)]
    project = SimpleNamespace(id=1, data_dir=tmp_path)
    calls = []
    monkeypatch.setattr(chunks, "filter_assembly_input_for_frames", lambda source, part, *a, **kw: {
        "ids": [fr.uuid for fr in part],
    })
    monkeypatch.setattr(chunks, "build_chunk_context", lambda *a, **kw: "ctx")
    monkeypatch.setattr(chunks, "merge_assembler_payloads", lambda parts: {
        "scenes": [row for part in parts for row in part["scenes"]],
        "ops": [row for part in parts for row in part["ops"]],
    })

    async def fake(project, context, payload, **kwargs):
        ids = payload["ids"]
        calls.append(ids)
        if len(ids) > 1:
            raise ValueError("validation failure")
        return {"scenes": [{"id": ids[0]}], "ops": [{"frame_uuid": ids[0]}]}

    monkeypatch.setattr(runner, "run_assembler", fake)
    result = await runner.run_assembler_chunked(project, frames, "vo", {}, max_frames=8)
    assert len(result["ops"]) == 8
    assert len(calls) == 15
    assert sum(len(part) == 1 for part in calls) == 8
