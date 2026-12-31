import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import adaptive_shots, nodes, shot_inputs


def row(ids, *, shot_id="S1-K1"):
    return {
        "id": shot_id, "логика_ids": ids, "реплики_ids": [],
        "пространство": {"initial": {}, "changes": []},
        "съемка": {
            "точность": "одна картинка", "задача": "предмет", "движение": "удержание позиции",
            "начало": {"план": "деталь", "точка": "стол", "высота": "метр",
                "направление": "на стол", "фокус": "карта", "видимые": [],
                "ракурс": {"горизонтальный": "спереди", "вертикальный": "на уровне объекта",
                           "показ": "прямой обзор"}},
            "стык": {"следующий": None, "тип": "конец сцены", "причина": "done"},
        },
    }


@pytest.fixture
def setup_scene(monkeypatch, tmp_path):
    monkeypatch.setattr(nodes, "_read_master", lambda *_: "{{ЛОГИКА}} {{РЕЕСТР}}")
    monkeypatch.setattr(nodes, "_render", lambda master, **kw: kw["ЛОГИКА"])
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *_: ("model", "medium"))
    return (SimpleNamespace(data_dir=tmp_path), {"id": "scene", "номер": 1, "начальное_состояние": {}},
            {"реплики": []}, {"таймлайн": [{"порядок": i} for i in range(1, 5)]})


@pytest.mark.parametrize("failure", ["refusal", "json", "ops", "filming"])
async def test_rejected_parent_is_bisected_without_full_retry(monkeypatch, setup_scene, failure):
    project, scene, speech, logic = setup_scene
    calls = []

    async def ask(project, key, prompt, accompany):
        beats = json.JSONDecoder().raw_decode(prompt)[0]["таймлайн"]
        ids = [beat["порядок"] for beat in beats]
        calls.append(ids)
        candidate = row(ids)
        rows = [candidate]
        if len(ids) > 1:
            if failure == "refusal":
                raise RuntimeError("provider refused request")
            if failure == "json":
                raise json.JSONDecodeError("invalid JSON", "{", 1)
            if failure == "ops":
                return {"ops": []}
            if failure == "filming":
                candidate["съемка"].pop("точность")
        return {"ops": [{"fields": {"кадры": rows}}]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    result = await nodes._plan_scene_shots(project, "node", scene, speech, {},
        registry=[{"id": "c01", "имя": "Иван"}], logic=logic)
    assert calls == [[1, 2, 3, 4], [1, 2], [1], [2], [3, 4], [3], [4]]
    assert [item["логика_ids"] for item in result.kadry] == [[1], [2], [3], [4]]
    assert [item["id"] for item in result.kadry] == [f"S1-K{i}" for i in range(1, 5)]


@pytest.mark.parametrize("difference", ["state", "staging"])
async def test_semantic_differences_accept_original_model_output_without_recovery(monkeypatch, setup_scene, difference):
    project, scene, speech, logic = setup_scene
    candidate = row([1, 2, 3, 4])
    if difference == "state":
        candidate["пространство"]["changes"] = [{"entity": "c01", "field": "pose",
            "from": "сидит", "to": "стоит", "action": "встал"}]
        rows = [candidate]
    else:
        candidate["логика_ids"] = [1, 2]
        candidate["кто_где"] = "c01 у стола"
        other = copy.deepcopy(candidate)
        other.update(id="S1-K2", логика_ids=[3, 4], кто_где="c01 у двери")
        candidate["съемка"]["стык"].update(следующий="S1-K2", тип="склейка")
        rows = [candidate, other]
    ask = AsyncMock(return_value={"ops": [{"fields": {"кадры": rows}}]})
    recovery = AsyncMock()
    monkeypatch.setattr(nodes, "_ask_json", ask)
    monkeypatch.setattr(adaptive_shots, "recover_scene_shots", recovery)
    result = await nodes._plan_scene_shots(project, "node", scene, speech, {},
        registry=[{"id": "c01", "имя": "Иван"}], logic=logic)
    ask.assert_awaited_once()
    recovery.assert_not_awaited()
    assert not result.problems
    assert [item["пространство"] for item in result.kadry] == [item["пространство"] for item in rows]
    if difference == "staging":
        assert [item["кто_где"] for item in result.kadry] == ["c01 у стола", "c01 у двери"]


@pytest.mark.parametrize("code", ["person1", "c99"])
def test_scene_validation_accepts_unvalidated_visible_character_codes(code):
    candidate = row([1])
    candidate["съемка"]["начало"]["видимые"] = [
        {"код": code, "часть_тела": "лицо", "место_в_изображении": "центр"},
    ]
    assert adaptive_shots.validate_scene_shots([candidate], {}, {"реплики": []},
        registry=[{"id": "c01", "имя": "Иван"}], logic={"таймлайн": [{"порядок": 1}]}) == []


@pytest.mark.parametrize("refs", [[], [1, 1], [2, 1]])
def test_dialogue_completeness_uses_only_logic_speech(refs):
    candidate = row([1])
    candidate["реплики_ids"] = refs
    issues = adaptive_shots.validate_scene_shots([candidate], {},
        {"реплики": [{"текст": "one"}, {"текст": "two"}]}, registry=[],
        logic={"таймлайн": [{"порядок": 1, "реплика": 1}]})
    assert "Шоты потеряли, повторили или переставили исходные реплики" in issues


def test_unused_source_dialogue_is_not_required():
    candidate = row([1])
    candidate["реплики_ids"] = [2]
    issues = adaptive_shots.validate_scene_shots([candidate], {},
        {"реплики": [{"текст": "one"}, {"текст": "two"}]}, registry=[],
        logic={"таймлайн": [{"порядок": 1, "реплика": 2}]})
    assert "Шоты потеряли, повторили или переставили исходные реплики" not in issues


def test_prepare_shots_logic_matches_used_replica_text():
    logic = {"сцены": [{"единицы": [
        {"порядок": 1, "слова": {"код": "c01", "кто": "c01", "текст": "used"}},
    ]}]}
    speech = {"реплики": [
        {"кто": "c01", "текст": "unused"},
        {"кто": "c01", "текст": "used"},
    ]}
    prepared = shot_inputs.prepare_shots_logic(logic, speech)
    assert prepared["сцены"][0]["единицы"][0]["реплика"] == 2


async def test_real_children_preserve_nonlocal_dialogue_ids(monkeypatch, setup_scene):
    project, scene, _, _ = setup_scene
    speech = {"реплики": [{"кто": "c01", "текст": f"реплика {i}"} for i in range(1, 5)]}
    logic = {"таймлайн": [{"порядок": i, "реплика": i} for i in range(1, 5)]}
    calls = []

    async def ask(project, key, prompt, accompany):
        ids = [beat["порядок"] for beat in json.JSONDecoder().raw_decode(prompt)[0]["таймлайн"]]
        calls.append(ids)
        if len(ids) == 4:
            raise ValueError("bad parent")
        candidate = row(ids)
        candidate["реплики_ids"] = ids
        return {"ops": [{"fields": {"кадры": [candidate]}}]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    result = await nodes._plan_scene_shots(project, "node", scene, speech, {}, registry=[], logic=logic)
    assert calls == [[1, 2, 3, 4], [1, 2], [3, 4]]
    assert [item["реплики_ids"] for item in result.kadry] == [[1, 2], [3, 4]]
    assert result.kadry[1]["реплики"] == speech["реплики"][2:]


async def test_single_logic_unit_recovery_attempts_leaf_once(monkeypatch, setup_scene):
    project, scene, speech, _ = setup_scene
    logic = {"таймлайн": [{"порядок": 1}]}
    ask = AsyncMock(side_effect=[ValueError("bad parent"),
        {"ops": [{"fields": {"кадры": [row([1])]}}]}])
    monkeypatch.setattr(nodes, "_ask_json", ask)
    result = await nodes._plan_scene_shots(project, "node", scene, speech, {}, registry=[], logic=logic)
    assert ask.await_count == 2
    assert result.kadry[0]["логика_ids"] == [1]


async def test_leaf_failure_retains_and_reuses_accepted_checkpoints(monkeypatch, setup_scene):
    project, scene, speech, logic = setup_scene
    calls = []
    fail = True

    async def ask(project, key, prompt, accompany):
        ids = [beat["порядок"] for beat in json.JSONDecoder().raw_decode(prompt)[0]["таймлайн"]]
        calls.append(ids)
        if len(ids) > 1 or (fail and ids == [3]):
            raise ValueError("bad response")
        return {"ops": [{"fields": {"кадры": [row(ids)]}}]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    with pytest.raises(RuntimeError):
        await nodes._plan_scene_shots(project, "node", scene, speech, {}, registry=[], logic=logic)
    accepted = [path for path in (project.data_dir / "shots-adaptive").rglob("*.json")
                if json.loads(path.read_text(encoding="utf-8")).get("complete")]
    assert len(accepted) == 2
    assert calls == [[1, 2, 3, 4], [1, 2], [1], [2], [3, 4], [3]]
    calls.clear()
    fail = False
    result = await nodes._plan_scene_shots(project, "node", scene, speech, {}, registry=[], logic=logic)
    assert calls == [[3], [4]]
    assert len(result.kadry) == 4
    assert all(path.is_file() for path in accepted)


async def test_child_error_does_not_start_nested_recovery(monkeypatch, setup_scene):
    project, scene, speech, logic = setup_scene
    ask = AsyncMock(side_effect=ValueError("bad JSON"))
    recovery = AsyncMock()
    monkeypatch.setattr(nodes, "_ask_json", ask)
    monkeypatch.setattr(adaptive_shots, "recover_scene_shots", recovery)
    with pytest.raises(ValueError, match="bad JSON"):
        await nodes._plan_scene_shots(project, "node", scene, speech, {}, registry=[], logic=logic,
                                      _batch_mode=True)
    ask.assert_awaited_once()
    recovery.assert_not_awaited()


async def test_staging_boundary_is_accepted_in_child_checkpoints(monkeypatch, setup_scene):
    project, scene, speech, _ = setup_scene
    logic = {"таймлайн": [{"порядок": i} for i in (1, 2)]}

    async def child(project, key, subscene, speech, background, **kwargs):
        ident = kwargs["logic"]["таймлайн"][0]["порядок"]
        candidate = row([ident])
        candidate["кто_где"] = "c01 у стола" if ident == 1 else "c01 у двери"
        return nodes._ShotAttempt([candidate], [])

    monkeypatch.setattr(nodes, "_plan_scene_shots", child)
    result = await adaptive_shots.recover_scene_shots(project, "node", scene, speech, {},
        registry=[{"id": "c01", "имя": "Иван"}], logic=logic)
    assert [item["кто_где"] for item in result.kadry] == ["c01 у стола", "c01 у двери"]
    accepted = [json.loads(path.read_text(encoding="utf-8"))
                for path in (project.data_dir / "shots-adaptive").rglob("*.json")]
    accepted = [part["result"] for part in accepted if part.get("complete")]
    assert len(accepted) == 2
    assert sorted(part[0]["логика_ids"] for part in accepted) == [[1], [2]]


async def test_control_error_propagates_without_recovery(monkeypatch, setup_scene):
    project, scene, speech, logic = setup_scene
    class BudgetExceeded(RuntimeError):
        pass

    ask = AsyncMock(side_effect=BudgetExceeded("budget"))
    recovery = AsyncMock()
    monkeypatch.setattr(nodes, "_ask_json", ask)
    monkeypatch.setattr(adaptive_shots, "recover_scene_shots", recovery)
    with pytest.raises(BudgetExceeded):
        await nodes._plan_scene_shots(project, "node", scene, speech, {}, registry=[], logic=logic)
    recovery.assert_not_awaited()
