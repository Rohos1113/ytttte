"""Event-controlled concurrency checks; all model and DB operations are local fakes."""
from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import apply, nodes
from app.services.plan_cinema import direct_prompt_node as direct
from app.services.plan_cinema import spatial_batch_planning as spatial


async def reached(event):
    await asyncio.wait_for(event.wait(), timeout=2)


@pytest.mark.asyncio
async def test_spatial_four_slots_refill_before_slow_groups_finish(monkeypatch, tmp_path):
    scenes = [{"номер": n, "место": f"place{n}"} for n in range(1, 7)]
    gates = {n: asyncio.Event() for n in range(1, 7)}
    started = {n: asyncio.Event() for n in gates}
    active = maximum = 0

    async def group(path, group_scenes, registry, ask):
        nonlocal active, maximum
        n = group_scenes[0]["номер"]
        active += 1
        maximum = max(maximum, active)
        started[n].set()
        try:
            await gates[n].wait()
            return {"locations": {"chosen": {"id": "chosen", "revision": 1,
                    "zones": [{"id": "inside", "description": "Комната"}], "anchors": []}},
                    "scenes": {str(n): {"location_id": "chosen", "initial_state": {}}}}
        finally:
            active -= 1

    monkeypatch.setattr(spatial, "load_spatial_plan", group)
    ask = AsyncMock(return_value={"scenes": {str(n): f"loc{n}" for n in gates}})
    task = asyncio.create_task(spatial.load_batched_spatial_plan(tmp_path / "plan.json", scenes, [], ask))
    try:
        await reached(started[4])
        assert active == maximum == 4
        assert not started[5].is_set()
        gates[2].set()
        await reached(started[5])
        assert not gates[1].is_set() and not gates[3].is_set() and not gates[4].is_set()
        assert active == maximum == 4
        for gate in gates.values():
            gate.set()
        result = await asyncio.wait_for(task, timeout=2)
        assert set(result["locations"]) == {f"loc{n}" for n in gates}
        assert maximum == 4
    finally:
        for gate in gates.values():
            gate.set()
        await asyncio.gather(task, return_exceptions=True)


def setup_direct(monkeypatch, tmp_path, count=6):
    monkeypatch.delenv("PLAN_CINEMA_SCENES", raising=False)
    monkeypatch.delenv("PLAN_CINEMA_SHOT_IDS", raising=False)
    scenes = [SimpleNamespace(id=n, uuid=f"scene{n}", number=n, image_prompt="old",
              attrs={"кадры": [{"id": f"S{n}-K1", "raw": n}]}) for n in range(1, count + 1)]
    owner = asyncio.current_task()
    calls = []
    in_db = False

    async def db_call(name, result=None):
        nonlocal in_db
        assert asyncio.current_task() is owner, "shared session used by model worker"
        assert not in_db, "concurrent shared session access"
        in_db = True
        calls.append(name)
        await asyncio.sleep(0)
        in_db = False
        return result

    monkeypatch.setattr(apply, "load_scenes", lambda *_: db_call("scenes", scenes))
    monkeypatch.setattr(apply, "load_characters", lambda *_: db_call("characters", {}))
    monkeypatch.setattr(apply, "load_backgrounds", lambda *_: db_call("backgrounds", {}))

    def compile_cards(project, frame, *args, **kwargs):
        card = copy.deepcopy(frame.attrs["кадры"][0])
        card["image_prompt"] = {"source_fingerprint": "fresh",
            "start": {"prompt": "START", "visible_characters": []}, "end": None}
        return {}, [card]

    monkeypatch.setattr(direct, "compile_cards", compile_cards)
    monkeypatch.setattr(direct, "location_reference", lambda *_: {"code": "loc"})
    monkeypatch.setattr(direct, "source_fingerprint", lambda *_: "fresh")
    writes = []

    async def write(session, project, uuid, attrs):
        await db_call("write")
        writes.append((uuid, attrs))

    monkeypatch.setattr(apply, "write_scene_attrs", write)
    artifact = Mock(return_value=tmp_path / "artifact.json")
    monkeypatch.setattr(apply, "save_artifact", artifact)
    session = SimpleNamespace(execute=lambda *_: db_call("refresh"), commit=lambda: db_call("commit"))
    return SimpleNamespace(scenes=scenes, session=session, project=SimpleNamespace(id=4),
                           writes=writes, calls=calls, artifact=artifact)


@pytest.mark.asyncio
async def test_direct_four_rolling_slots_and_serialized_fresh_commits(monkeypatch, tmp_path):
    # run_prompts owns the session on this coroutine; the controller only opens API gates.
    state = setup_direct(monkeypatch, tmp_path)
    gates = {n: asyncio.Event() for n in range(1, 7)}
    started = {n: asyncio.Event() for n in gates}
    active = maximum = 0
    attempts = []

    async def ask(project, node_key, request, description):
        nonlocal active, maximum
        n = next(n for n in gates if f'"S{n}-K1"' in request)
        attempts.append(n)
        active += 1
        maximum = max(maximum, active)
        started[n].set()
        try:
            await gates[n].wait()
            return {"кадры": [{"id": f"S{n}-K1", "промт_картинки": f"START {n}"}]}
        finally:
            active -= 1

    monkeypatch.setattr(nodes, "_ask_json", ask)

    async def control():
        try:
            await reached(started[4])
            assert active == maximum == 4
            assert not started[5].is_set()
            # Simulate a concurrent edit to an unrelated card: commit must refresh and merge it.
            state.scenes[1].attrs["кадры"].append({"id": "untouched", "raw": "edited"})
            gates[2].set()
            await reached(started[5])
            assert not gates[1].is_set() and not gates[3].is_set() and not gates[4].is_set()
            assert maximum == 4
        finally:
            for gate in gates.values():
                gate.set()

    controller = asyncio.create_task(control())
    try:
        result = await asyncio.wait_for(direct.run_prompts(state.session, state.project, node_key="prompts"), 3)
        await controller
    finally:
        for gate in gates.values():
            gate.set()
        await asyncio.gather(controller, return_exceptions=True)
    assert "6 шотов" in result.reply_text
    assert len(attempts) == 6 and maximum == 4
    assert len(state.writes) == state.calls.count("refresh") == state.calls.count("commit") == 6
    written = dict(state.writes)["scene2"]["кадры"]
    assert written[-1] == {"id": "untouched", "raw": "edited"}
    assert state.calls[3:] == ["refresh", "characters", "backgrounds", "write", "commit"] * 6


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [False, True])
async def test_direct_retry_validation_and_stale_write_rejection(monkeypatch, tmp_path, stale):
    state = setup_direct(monkeypatch, tmp_path, count=1)
    requests = []

    async def ask(project, node_key, request, description):
        requests.append(request)
        if len(requests) == 1:
            return {"кадры": []}
        if stale:
            state.scenes[0].attrs["кадры"][0]["raw"] = "edited"
        return {"кадры": [{"id": "S1-K1", "промт_картинки": "START"}]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    monkeypatch.setattr(direct, "source_fingerprint", lambda raw, *_: "fresh" if raw["raw"] == 1 else "stale")
    if stale:
        with pytest.raises(ValueError, match="изменились"):
            await direct.run_prompts(state.session, state.project, node_key="prompts")
        assert not state.writes and "commit" not in state.calls
        state.artifact.assert_not_called()
    else:
        await direct.run_prompts(state.session, state.project, node_key="prompts")
        assert len(state.writes) == 1
    assert len(requests) == 2
    assert requests[1].startswith(requests[0]) and "Исправь отказ проверки" in requests[1]
