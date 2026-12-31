"""Task19/v9 actual Shots closures: isolated tmp checkpoints, mocked transport."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import nodes, spatial_planning
from tests.test_shot_filming import endpoint


def rows():
    return [{"id": "S1-K1", "порядок": 1, "номер": 1, "сцена": 1, "место": "Дом",
             "действие": "Отец стоит у стола и слушает.", "логика_ids": [1],
             "кто_где": "Отец (c01) — у стола.", "позы": "Отец (c01) — стоит.",
             "реплики_ids": [], "реплики": [], "говорит": "", "реплика": "",
             "пространство": {"initial": {"c01": {"zone": "у стола", "pose": "стоит", "visible": True,
                                                    "facing": "на север", "holding": [], "appearance": "c01"}}, "changes": []},
             "съемка": {"точность": "одна картинка", "задача": "Показать отца", "начало": endpoint("c01"),
                        "движение": "Удержание позиции",
                        "стык": {"следующий": None, "тип": "конец сцены", "причина": "Итог"}}}]


@pytest.fixture
def wiring(monkeypatch, tmp_path):
    frame = SimpleNamespace(uuid="scene-one", number=1, attrs={"логика_сцены": {"таймлайн": [{"порядок": 1}]}})
    untouched = SimpleNamespace(uuid="scene-two", number=2, attrs={"sentinel": "unchanged"})
    passport = {"id": "room", "description": "Дом со столом"}
    plan = {"locations": {"room": passport}, "scenes": {str(i): {"location_id": "room", "initial_state": {}} for i in (1, 2)}}
    (tmp_path / "spatial-layout-v1.json").write_text(json.dumps({"plan": plan}), encoding="utf-8")
    project = SimpleNamespace(id=4, data_dir=tmp_path)
    session = SimpleNamespace(commit=AsyncMock())
    apply = SimpleNamespace(load_scenes=AsyncMock(return_value=[frame, untouched]),
                            load_backgrounds=AsyncMock(return_value={}),
                            load_characters=AsyncMock(return_value={"c01": {"id": "c01", "имя": "Отец"}}),
                            write_scene_attrs=AsyncMock(), save_artifact=Mock(return_value=tmp_path / "artifact.json"))
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_vo", lambda: SimpleNamespace(shots_node_vo_source=lambda *_: None))
    monkeypatch.setattr(nodes, "_scene_dict", lambda f: {"id": f.uuid, "номер": f.number, "место": "Дом", "фон": ""})
    monkeypatch.setattr(nodes, "_speech_of", lambda *_: {"реплики": []})
    monkeypatch.setattr(nodes, "_read_master", lambda *_: "V9 optional pair master with sparse initial")
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *_: {"model": "mock-no-network"})
    monkeypatch.setattr(spatial_planning, "plan_problems", lambda *_: [])
    monkeypatch.setenv("PLAN_CINEMA_SCENES", "1")
    monkeypatch.setenv("PLAN_CINEMA_PARTIAL_WRITE", "1")
    jobs_seen = []

    async def serial(jobs, ask, commit, **_):
        jobs_seen.extend(copy.deepcopy(jobs))
        for job in jobs:
            await commit(await ask(job))

    monkeypatch.setattr(nodes, "_run_in_batches", serial)
    planner = AsyncMock(return_value=nodes._ShotAttempt(rows(), []))
    monkeypatch.setattr(nodes, "_plan_scene_shots", planner)
    return SimpleNamespace(project=project, session=session, apply=apply, planner=planner,
                           frame=frame, untouched=untouched, jobs=jobs_seen, tmp=tmp_path)


async def test_fresh_v9_single_publishes_sparse_only_selected_scene_and_safe_replay(wiring):
    w = wiring
    before_other = copy.deepcopy(w.untouched.attrs)
    await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    w.planner.assert_awaited_once()
    assert len(w.jobs) == 1 and w.jobs[0]["scene"]["номер"] == 1
    assert w.jobs[0]["scene"]["паспорт_локации"]["id"] == "room"
    assert w.planner.await_args.args[2]["начальное_состояние"] == {}
    write = w.apply.write_scene_attrs.await_args.args
    assert write[2] == "scene-one"
    fields = write[3]
    card = fields["кадры"][0]
    assert "state" not in card["пространство"]
    assert card["пространство"]["changes"] == []
    assert card["пространство"]["initial"]["c01"]["zone"] == "у стола"
    assert not {"номер", "говорит", "реплика"}.intersection(card)
    assert card["съемка"]["точность"] == "одна картинка"
    assert not {"конец", "изменения", "причина_пары"}.intersection(card["съемка"])
    assert fields["конечное_состояние"]["c01"]["zone"] == "у стола"
    assert w.untouched.attrs == before_other
    checkpoints = list((w.tmp / "shots-received").glob("scene-001-*.json"))
    assert len(checkpoints) == 1
    saved = json.loads(checkpoints[0].read_text(encoding="utf-8"))
    assert saved["complete"] and "state" not in saved["кадры"][0]["пространство"]
    assert "конец" not in saved["кадры"][0]["съемка"]
    await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    w.planner.assert_awaited_once()
    assert w.apply.write_scene_attrs.await_count == 2


async def test_run_shots_never_requests_full_scene_before_pairs(wiring):
    w = wiring
    w.frame.attrs["логика_сцены"]["таймлайн"] = [{"порядок": i} for i in range(1, 7)]

    async def model(project, key, scene, speech, background, **kwargs):
        ids = [beat["порядок"] for beat in kwargs["logic"]["таймлайн"]]
        assert len(ids) <= 2
        assert kwargs["_batch_mode"] is True
        candidate = rows()
        candidate[0]["логика_ids"] = ids
        return nodes._ShotAttempt(candidate, [])

    w.planner.side_effect = model
    await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    assert [[beat["порядок"] for beat in call.kwargs["logic"]["таймлайн"]]
            for call in w.planner.await_args_list] == [[1, 2], [3, 4], [5, 6]]
    assert len(w.apply.write_scene_attrs.await_args.args[3]["кадры"]) == 3


async def test_run_shots_keeps_existing_accepted_scene_untouched(wiring):
    w = wiring
    accepted = rows()
    w.frame.attrs["кадры"] = accepted
    before = copy.deepcopy(w.frame.attrs)
    await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    w.planner.assert_not_awaited()
    w.apply.write_scene_attrs.assert_not_awaited()
    assert w.frame.attrs == before


async def test_changed_spatial_initial_invalidates_checkpoint_without_repeating_known_facts(wiring):
    w = wiring
    plan_path = w.tmp / "spatial-layout-v1.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["plan"]["scenes"]["1"]["initial_state"] = {"door": {"door": "closed"}}
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    assert w.planner.await_count == 1
    assert w.planner.await_args.args[2]["начальное_состояние"] == {"door": {"door": "closed"}}
    plan["plan"]["scenes"]["1"]["initial_state"]["door"]["door"] = "open"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    assert w.planner.await_count == 2
    assert w.planner.await_args.args[2]["начальное_состояние"] == {"door": {"door": "open"}}
    fields = w.apply.write_scene_attrs.await_args.args[3]
    assert fields["конечное_состояние"]["door"] == {"door": "open"}
    assert "door" not in fields["кадры"][0]["пространство"]["initial"]
    checkpoints = list((w.tmp / "shots-received").glob("scene-001-*.json"))
    assert len(checkpoints) == 2
    saved = [json.loads(path.read_text(encoding="utf-8")) for path in checkpoints]
    assert len({item["source_key"] for item in saved}) == 2
    assert {item["initial_state"]["door"]["door"] for item in saved} == {"closed", "open"}


@pytest.mark.parametrize("difference", ["no_op", "wrong_from", "initial", "from_null"])
async def test_fresh_response_semantic_state_difference_is_published(wiring, difference):
    w = wiring
    candidate = rows()
    space = candidate[0]["пространство"]
    target = "у стола" if difference == "no_op" else "у двери"
    if difference == "initial":
        space["initial"]["c01"]["zone"] = target
    else:
        before = None if difference == "from_null" else "у стола" if difference == "no_op" else "у окна"
        space["changes"] = [{"entity": "c01", "field": "zone", "from": before,
                             "to": target, "action": "Модель задала положение"}]
    w.planner.return_value = nodes._ShotAttempt(candidate, [])
    await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    w.planner.assert_awaited_once()
    fields = w.apply.write_scene_attrs.await_args.args[3]
    assert fields["конечное_состояние"]["c01"]["zone"] == target
    stored = fields["кадры"][0]["пространство"]
    if difference in ("no_op", "wrong_from"):
        assert stored["changes"] == space["changes"]
    else:
        assert stored["initial"]["c01"]["zone"] == target
    assert len(list((w.tmp / "shots-received").glob("*.json"))) == 1


@pytest.mark.parametrize("fault", ["missing_mode", "persisted_state", "single_with_end"])
async def test_fresh_response_strict_wire_fault_is_rejected_before_publish(wiring, fault):
    w = wiring
    invalid = rows()
    if fault == "missing_mode":
        invalid[0]["съемка"].pop("точность")
    elif fault == "single_with_end":
        invalid[0]["съемка"]["конец"] = copy.deepcopy(invalid[0]["съемка"]["начало"])
    else:
        invalid[0]["пространство"]["state"] = copy.deepcopy(invalid[0]["пространство"]["initial"])
    w.planner.return_value = nodes._ShotAttempt(invalid, [])
    with pytest.raises(RuntimeError):
        await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    w.apply.write_scene_attrs.assert_not_awaited()
