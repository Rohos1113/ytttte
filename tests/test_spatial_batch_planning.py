import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import spatial_batch_planning as batch
from app.services.plan_cinema.spatial_planning import load_spatial_plan


@pytest.mark.asyncio
async def test_custom_mapping_and_passport_prompts(tmp_path, scenes):
    selected = scenes[:1]
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        if prompt.startswith("MAPCUSTOM"):
            return {"scenes": {"1": "home"}}
        return fragment(selected)

    result = await batch.load_batched_spatial_plan(
        tmp_path / "plan.json", selected, [{"id": "c01"}], ask,
        mapping_prompt="MAPCUSTOM {{СЦЕНЫ}}",
        passport_prompt="PASSPORTCUSTOM {{СЦЕНЫ}} REGISTRY {{РЕЕСТР}}",
    )
    assert len(calls) == 2
    assert "SOURCE1" not in calls[0]
    assert "PASSPORTCUSTOM" in calls[1] and "SOURCE1" in calls[1]
    assert 'REGISTRY [{"id": "c01"}]' in calls[1]
    assert result["scenes"]["1"]["location_id"] == "home"


def fragment(scenes):
    return {"locations": {"chosen": {"id": "chosen", "revision": 1,
        "zones": [{"id": "inside", "description": "Комната"}], "anchors": []}},
        "scenes": {str(s["номер"]): {"location_id": "chosen", "initial_state": {}} for s in scenes}}


@pytest.fixture
def scenes():
    return [{"номер": n, "место": f"place{n}", "сцена": f"SOURCE{n}"} for n in range(1, 5)]


@pytest.mark.asyncio
async def test_cap_four_merge_and_final_cache_compatible(tmp_path, monkeypatch, scenes):
    active = maximum = 0
    gate = asyncio.Event()
    calls = []

    async def group(path, group_scenes, registry, ask):
        nonlocal active, maximum
        calls.append(group_scenes)
        active += 1
        maximum = max(maximum, active)
        if active == 4:
            gate.set()
        await gate.wait()
        await asyncio.sleep(0)
        active -= 1
        return fragment(group_scenes)

    monkeypatch.setattr(batch, "load_spatial_plan", group)
    ask = AsyncMock(return_value={"scenes": {str(n): f"loc{n}" for n in range(1, 5)}})
    path = tmp_path / "plan.json"
    result = await batch.load_batched_spatial_plan(path, scenes, [], ask)
    assert maximum == 4 and len(calls) == 4 and ask.await_count == 1
    assert set(result["locations"]) == {"loc1", "loc2", "loc3", "loc4"}
    assert "SOURCE1" not in ask.await_args.args[0]
    never = AsyncMock(side_effect=AssertionError("No model call expected"))
    assert await load_spatial_plan(path, scenes, [], never) == result
    never.assert_not_awaited()


@pytest.mark.asyncio
async def test_completed_group_resumed_after_other_group_failure(tmp_path, scenes):
    selected = scenes[:2]
    path = tmp_path / "plan.json"
    calls = []
    fail = True

    async def ask(prompt):
        calls.append(prompt)
        if 'Объедини названия' in prompt:
            return {"scenes": {"1": "home", "2": "shop"}}
        if "локации shop." in prompt and fail:
            raise RuntimeError("temporary failure")
        group = [selected[0]] if "локации home." in prompt else [selected[1]]
        return fragment(group)

    with pytest.raises(RuntimeError, match="Не все паспорта"):
        await batch.load_batched_spatial_plan(path, selected, [], ask)
    assert not path.exists()
    assert (tmp_path / "plan-parts" / "home" / "plan.json").exists()
    fail = False
    calls.clear()
    result = await batch.load_batched_spatial_plan(path, selected, [], ask)
    assert len(calls) == 1 and "локации shop." in calls[0]
    assert set(result["locations"]) == {"home", "shop"}


@pytest.mark.asyncio
async def test_bad_mapping_two_attempts_no_final_write(tmp_path, scenes):
    ask = AsyncMock(return_value={"scenes": {"1": "../bad"}})
    path = tmp_path / "plan.json"
    with pytest.raises(RuntimeError, match="Карта локаций"):
        await batch.load_batched_spatial_plan(path, scenes, [], ask)
    assert ask.await_count == 2 and not path.exists()


@pytest.mark.asyncio
async def test_corrupt_cached_mapping_fails_closed_without_calls(tmp_path, scenes):
    folder = tmp_path / "plan-parts"
    folder.mkdir()
    (folder / "location-map.json").write_text("[]", encoding="utf-8")
    ask = AsyncMock()
    with pytest.raises(RuntimeError):
        await batch.load_batched_spatial_plan(tmp_path / "plan.json", scenes, [], ask)
    ask.assert_not_awaited()


@pytest.mark.asyncio
async def test_changed_source_cached_mapping_requires_explicit_version(tmp_path, scenes):
    folder = tmp_path / "plan-parts"
    folder.mkdir()
    (folder / "location-map.json").write_text(json.dumps({"source_key": "old", "mapping": {"scenes": {}}}), encoding="utf-8")
    ask = AsyncMock()
    with pytest.raises(RuntimeError, match="изменились"):
        await batch.load_batched_spatial_plan(tmp_path / "plan.json", scenes, [], ask)
    ask.assert_not_awaited()


@pytest.mark.asyncio
async def test_same_location_scenes_merged_and_repeated_initial_empty(tmp_path, scenes):
    selected = scenes[:2]
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return {"scenes": {"1": "home", "2": "home"}} if len(calls) == 1 else fragment(selected)

    result = await batch.load_batched_spatial_plan(tmp_path / "plan.json", selected, [], ask)
    assert len(calls) == 2 and len(result["locations"]) == 1
    assert result["scenes"]["2"]["initial_state"] == {}
    assert result["scenes"]["1"]["location_id"] == "home"


@pytest.mark.asyncio
async def test_duplicate_source_numbers_fail_before_calls(tmp_path, scenes):
    ask = AsyncMock()
    with pytest.raises(RuntimeError, match="уникальны"):
        await batch.load_batched_spatial_plan(tmp_path / "plan.json", [scenes[0], scenes[0]], [], ask)
    ask.assert_not_awaited()
