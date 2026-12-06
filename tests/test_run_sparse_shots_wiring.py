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
             "действие": "Отец стоит у стола и слушает.", "логика_ids": [],
             "кто_где": "Отец (c01) — у стола.", "позы": "Отец (c01) — стоит.",
             "реплики_ids": [], "реплики": [], "говорит": "", "реплика": "",
             "пространство": {"initial": {"c01": {"zone": "у стола", "pose": "стоит", "visible": True,
                                                    "facing": "на север", "holding": [], "appearance": "c01"}}, "changes": []},
             "съемка": {"точность": "одна картинка", "задача": "Показать отца", "начало": endpoint("c01"),
                        "движение": "Удержание позиции",
                        "стык": {"следующий": None, "тип": "конец сцены", "причина": "Итог"}}}]


@pytest.fixture
def wiring(monkeypatch, tmp_path):
    frame = SimpleNamespace(uuid="scene-one", number=1, attrs={"логика_сцены": {"таймлайн": []}})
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


async def test_fresh_response_noop_transition_is_rejected_before_publish(wiring):
    w = wiring
    invalid = rows()
    invalid[0]["пространство"]["changes"] = [{"entity": "c01", "field": "zone", "from": "у стола", "to": "у стола", "action": "Нет изменения"}]
    w.planner.return_value = nodes._ShotAttempt(invalid, [])
    with pytest.raises(RuntimeError, match="проверку"):
        await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    assert w.planner.await_count == 2
    w.apply.write_scene_attrs.assert_not_awaited()
    assert not list((w.tmp / "shots-received").glob("*.json"))


@pytest.mark.parametrize("fault", ["missing_mode", "from_null", "persisted_state", "single_with_end"])
async def test_fresh_response_strict_wire_fault_is_rejected_before_publish(wiring, fault):
    w = wiring
    invalid = rows()
    if fault == "missing_mode":
        invalid[0]["съемка"].pop("точность")
    elif fault == "single_with_end":
        invalid[0]["съемка"]["конец"] = copy.deepcopy(invalid[0]["съемка"]["начало"])
    elif fault == "from_null":
        initial = invalid[0]["пространство"].pop("initial")
        invalid[0]["пространство"]["initial"] = {}
        invalid[0]["пространство"]["changes"] = [
            {"entity": entity, "field": field, "from": None, "to": value, "action": "Исходное положение"}
            for entity, fields in initial.items() for field, value in fields.items()
        ]
    else:
        invalid[0]["пространство"]["state"] = copy.deepcopy(invalid[0]["пространство"]["initial"])
    w.planner.return_value = nodes._ShotAttempt(invalid, [])
    with pytest.raises(RuntimeError):
        await nodes._run_shots(w.session, w.project, node_key="actual-shots")
    w.apply.write_scene_attrs.assert_not_awaited()
