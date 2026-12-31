import copy
import json

import pytest

from app.services.plan_cinema.spatial_planning import load_spatial_plan, plan_problems


@pytest.mark.asyncio
async def test_custom_passport_master_and_literal_source_placeholders(tmp_path, plan, scenes):
    scenes[0]["сцена"] = "literal {{РЕЕСТР}}"
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return plan

    await load_spatial_plan(tmp_path / "custom.json", scenes, [{"id": "c01"}], ask,
                            master_prompt="CUSTOM {{СЦЕНЫ}} REG {{РЕЕСТР}}")
    assert calls[0].startswith("CUSTOM ")
    assert "literal {{РЕЕСТР}}" in calls[0]
    assert 'REG [{"id": "c01"}]' in calls[0]
    assert "Ты постановщик" not in calls[0]


@pytest.fixture
def scenes():
    return [{"номер": 1, "место": "Комната, день", "сцена": "Входит человек."},
            {"номер": 2, "место": "Комната, вечер", "сцена": "Человек уходит."}]


@pytest.fixture
def plan():
    return {"locations": {"room": {"id": "room", "revision": 1,
        "zones": [{"id": "entry", "description": "Возле входа"},
                  {"id": "offstage", "description": "Вне помещения"}],
        "anchors": [{"id": "door", "zone": "entry", "description": "Входная дверь"}],
    }}, "scenes": {
        "1": {"location_id": "room", "initial_state": {"c01": {"zone": "offstage", "holding": [], "visible": False}}},
        "2": {"location_id": "room", "initial_state": {}},
    }}


def test_minimal_passports_and_initial_state(plan, scenes):
    assert plan_problems(plan, scenes) == []


@pytest.mark.parametrize("mutation", [
    lambda p: p["scenes"].pop("2"),
    lambda p: p["scenes"]["1"].update(location_id="unknown"),
    lambda p: p["scenes"]["1"]["initial_state"]["c01"].update(zone="unknown"),
    lambda p: p["locations"]["room"]["zones"].append({"id": "entry", "description": "duplicate"}),
    lambda p: p["locations"]["room"]["anchors"][0].update(zone="unknown"),
    lambda p: p["locations"]["room"].update(id="different"),
    lambda p: p["scenes"]["1"].update(initial_state=[]),
])
def test_plan_rejects_invalid_mapping_zones_and_duplicates(plan, scenes, mutation):
    mutation(plan)
    assert plan_problems(plan, scenes)


@pytest.mark.asyncio
async def test_saved_plan_freezes_and_uses_no_more_model_calls(tmp_path, plan, scenes):
    path = tmp_path / "plan.json"
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return copy.deepcopy(plan)

    assert await load_spatial_plan(path, scenes, [], ask) == plan
    frozen = path.read_bytes()
    assert await load_spatial_plan(path, scenes, [], ask) == plan
    assert len(calls) == 1
    assert path.read_bytes() == frozen
    changed = copy.deepcopy(scenes)
    changed[0]["сцена"] = "Другой источник."
    # Изменённые источники дают новую версию паспорта: прежняя сохраняется
    # рядом как архив, а не превращается в отказ ноды.
    assert await load_spatial_plan(path, changed, [], ask) == plan
    assert len(calls) == 2
    assert list(path.parent.glob("plan.old-*.json"))
    # Реестр тоже источник: смена реестра — снова новая версия, не отказ.
    assert await load_spatial_plan(path, scenes, [{"id": "c02"}], ask) == plan
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_invalid_then_repaired_plan_includes_issues(tmp_path, plan, scenes):
    invalid = copy.deepcopy(plan)
    invalid["scenes"]["1"]["location_id"] = "unknown"
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return invalid if len(calls) == 1 else plan

    assert await load_spatial_plan(tmp_path / "plan.json", scenes, [], ask) == plan
    assert len(calls) == 2
    assert "Исправь предыдущий план" in calls[1]
    assert "неизвестная локация" in calls[1]


@pytest.mark.asyncio
async def test_failure_is_bounded_and_does_not_save(tmp_path, scenes):
    path = tmp_path / "plan.json"
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return {}

    with pytest.raises(RuntimeError, match="не приняты"):
        await load_spatial_plan(path, scenes, [], ask)
    assert len(calls) == 2
    assert not path.exists()


@pytest.mark.asyncio
async def test_repeated_initial_state_requires_repair(tmp_path, plan, scenes):
    invalid = copy.deepcopy(plan)
    invalid["scenes"]["2"]["initial_state"] = {"c01": {"zone": "entry"}}
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return invalid if len(calls) == 1 else plan

    assert await load_spatial_plan(tmp_path / "plan.json", scenes, [], ask) == plan
    assert "повторный initial_state" in calls[1]


@pytest.mark.asyncio
async def test_corrupted_saved_plan_fails_without_model_call(tmp_path, plan, scenes):
    path = tmp_path / "plan.json"

    async def ask(prompt):
        return plan

    await load_spatial_plan(path, scenes, [], ask)
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved["plan"]["scenes"].pop("2")
    path.write_text(json.dumps(saved), encoding="utf-8")

    async def never(prompt):
        pytest.fail("Corrupted cached plan must not trigger generation")

    with pytest.raises(RuntimeError, match="Повреждён"):
        await load_spatial_plan(path, scenes, [], never)
