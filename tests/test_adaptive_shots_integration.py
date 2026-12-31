from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import adaptive_shots, nodes, shot_state


async def test_scene_parts_keep_global_logic_dialogue_ids_and_carry_state(monkeypatch, tmp_path):
    scene = {"id": "scene-x", "номер": 14, "начальное_состояние": {"c01": {"holding": []}}}
    speech = {"реплики": [{"текст": "one"}, {"текст": "two"}]}
    logic = {"таймлайн": [{"порядок": 1, "реплика": 1}, {"порядок": 2, "реплика": 2}]}
    received = []

    async def model(project, key, subscene, fullspeech, background, **kwargs):
        beat = kwargs["logic"]["таймлайн"][0]
        received.append((beat["порядок"], subscene["начальное_состояние"], fullspeech))
        return nodes._ShotAttempt([{"id": "S14-K1", "логика_ids": [beat["порядок"]],
                                   "реплики_ids": [beat["реплика"]],
                                   "пространство": {"initial": {}, "changes": []},
                                   "съемка": {"точность": "одна картинка", "задача": "предмет",
                                       "движение": "удержание позиции",
                                       "начало": {"план": "деталь", "точка": "у стола", "высота": "метр",
                                           "направление": "на стол", "фокус": "карта", "видимые": [],
                                           "ракурс": {"горизонтальный": "спереди", "вертикальный": "на уровне объекта",
                                                      "показ": "прямой обзор"}},
                                       "стык": {"следующий": None, "тип": "конец сцены", "причина": "done"}}}], [])

    monkeypatch.setattr(nodes, "_plan_scene_shots", model)
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *_: ("same-model", "same-effort"))
    monkeypatch.setattr(nodes, "_read_master", lambda *_: "unchanged prompt")
    monkeypatch.setattr(shot_state, "compact_shots", lambda rows, initial: rows)
    monkeypatch.setattr(shot_state, "hydrate_shots", lambda rows, initial: [
        {"пространство": {"state": {"c01": {"holding": ["card"]}}}}
    ])
    result = await adaptive_shots.recover_scene_shots(SimpleNamespace(data_dir=tmp_path), "node",
                                                      scene, speech, {}, registry=[], logic=logic)
    assert [r["id"] for r in result.kadry] == ["S14-K1", "S14-K2"]
    assert [r["логика_ids"] for r in result.kadry] == [[1], [2]]
    assert [r["реплики_ids"] for r in result.kadry] == [[1], [2]]
    assert received[1][1] == {"c01": {"holding": ["card"]}}
    assert result.kadry[0]["съемка"]["стык"]["следующий"] == "S14-K2"
    assert result.kadry[0]["съемка"]["стык"]["тип"] == "склейка"
    assert result.kadry[-1]["съемка"]["стык"]["тип"] == "конец сцены"
    assert all(item[2] is speech for item in received)


async def test_proactive_pairs_carry_accepted_state_and_reuse_checkpoints(monkeypatch, tmp_path):
    from tests.test_adaptive_shots_failures import row

    scene = {"id": "x", "номер": 1, "начальное_состояние": {"c01": {"pose": "start"}}}
    logic = {"таймлайн": [{"порядок": i} for i in range(1, 7)]}
    received = []

    async def model(project, key, subscene, speech, background, **kwargs):
        ids = [beat["порядок"] for beat in kwargs["logic"]["таймлайн"]]
        received.append((ids, subscene["начальное_состояние"]))
        candidate = row(ids)
        candidate["пространство"] = {"initial": {}, "changes": [{
            "entity": "c01", "field": "pose", "from": subscene["начальное_состояние"]["c01"]["pose"],
            "to": str(ids[-1]), "action": "move"}]}
        return nodes._ShotAttempt([candidate], [])

    monkeypatch.setattr(nodes, "_plan_scene_shots", model)
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *_: ("model", "medium"))
    monkeypatch.setattr(nodes, "_read_master", lambda *_: "master")
    project = SimpleNamespace(data_dir=tmp_path)
    result = await adaptive_shots.generate_scene_shots(project, "node", scene, {"реплики": []}, {},
                                                       registry=[], logic=logic)
    assert received == [([1, 2], {"c01": {"pose": "start"}}),
                        ([3, 4], {"c01": {"pose": "2"}}), ([5, 6], {"c01": {"pose": "4"}})]
    assert [item["логика_ids"] for item in result.kadry] == [[1, 2], [3, 4], [5, 6]]
    assert [item["id"] for item in result.kadry] == ["S1-K1", "S1-K2", "S1-K3"]
    received.clear()
    replay = await adaptive_shots.generate_scene_shots(project, "node", scene, {"реплики": []}, {},
                                                       registry=[], logic=logic)
    assert received == []
    assert replay == result


async def test_unused_speech_does_not_block_before_provider(monkeypatch, tmp_path):
    call = AsyncMock(side_effect=RuntimeError("provider reached"))
    monkeypatch.setattr(nodes, "_plan_scene_shots", call)
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *_: ("model", "medium"))
    monkeypatch.setattr(nodes, "_read_master", lambda *_: "master")
    with pytest.raises(RuntimeError, match="provider reached"):
        await adaptive_shots.recover_scene_shots(SimpleNamespace(data_dir=tmp_path), "node",
            {"id": "x", "номер": 1}, {"реплики": [{"текст": "missing"}]}, {},
            registry=[], logic={"таймлайн": [{"порядок": 1}]})
    call.assert_awaited()
