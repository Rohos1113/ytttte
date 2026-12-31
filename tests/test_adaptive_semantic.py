import json
from types import SimpleNamespace

import pytest

from app.services.plan_cinema import adaptive_semantic as semantic
from app.services.plan_cinema import nodes


def setup(monkeypatch):
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *args: ("mock", None))
    monkeypatch.setattr(nodes, "_read_group_prompt", lambda *args: "review")
    monkeypatch.setattr(nodes, "_render", lambda master, **kw: json.dumps({"master": master, **kw}))


def logic_payload(place, after, reply=1):
    return {"начальное_состояние": [{"код": "c01", "место": place, "поза": "стоит", "занятие": "ждёт", "держит": []}],
            "входы": [], "таймлайн": [
                {"порядок": 1, "код": "c01", "что_делает": "жест", "причина": "сигнал", "место_после": after,
                 "поза_после": "стоит", "движение": "шаг" if place != after else "", "держит_после": [], "реплика": None},
                {"порядок": 2, "код": "c01", "что_делает": "говорит", "причина": "ответ", "место_после": after,
                 "поза_после": "стоит", "движение": "", "держит_после": [], "реплика": reply}], "предметы": []}


@pytest.mark.asyncio
async def test_logic_split_state_interleaving_and_resume(monkeypatch, tmp_path):
    setup(monkeypatch)
    calls = []
    fail = True

    async def ask(project, key, prompt, accompany):
        data = json.loads(prompt)
        if data["master"] == "review":
            return {"ок": True, "проблемы": []}
        lines = json.loads(data["РЕЧЬ"])["реплики"]
        calls.append([row["текст"] for row in lines])
        if len(lines) > 1:
            raise ValueError("invalid JSON")
        scene = json.loads(data["СЦЕНА"])
        assert "контекст_полной_сцены" in scene
        if lines[0]["текст"] == "второй":
            assert scene["начальное_состояние"][0]["место"] == "окно"
            assert "первый" not in scene["событие"]
            if fail:
                raise ValueError("validator rejection at leaf")
            return logic_payload("окно", "дверь")
        return logic_payload("стол", "окно")

    monkeypatch.setattr(nodes, "_ask_json", ask)
    scene = {"номер": 1, "сцена": "Жест, первый ответ. Шаг, второй ответ.", "событие": "Жест, первый ответ. Шаг, второй ответ."}
    speech = {"тип": "диалог", "реплики": [{"кто": "c01", "текст": "первый"}, {"кто": "c01", "текст": "второй"}]}
    args = (SimpleNamespace(data_dir=tmp_path), "logic", scene, speech, [{"id": "c01"}], "master", "previous", "following")
    with pytest.raises(RuntimeError):
        await semantic.scene_logic(*args)
    fail = False
    result = await semantic.scene_logic(*args)
    assert calls == [["первый", "второй"], ["первый"], ["второй"], ["второй"]]
    assert [row["порядок"] for row in result["таймлайн"]] == [1, 2, 3, 4]
    assert [row["реплика"] for row in result["таймлайн"]] == [None, 1, None, 2]
    assert result["после_сцены"][0]["место"] == "дверь"


@pytest.mark.asyncio
async def test_dialogue_owned_points_critic_split_and_resume(monkeypatch, tmp_path):
    setup(monkeypatch)
    calls = []
    fail = True
    monkeypatch.setattr(nodes, "_gates", lambda: SimpleNamespace(dialog_problems=lambda *args, **kw: []))

    async def ask(project, key, prompt, accompany):
        if "МАТЕРИАЛЫ:" in prompt:
            material = json.loads(prompt.split("МАТЕРИАЛЫ:\n")[1])
            if len(material["текущая_сцена"].get("id_плана") or []) > 1:
                return {"ok": False, "problems": ["too broad"]}
            return {"ok": True, "problems": []}
        data = json.loads(prompt)
        plan = data["ПЛАН"]
        calls.append(plan)
        if plan.startswith("P2"):
            assert "речь_уже_отыграна" in json.loads(data["СЦЕНА"])
            if fail:
                raise ValueError("invalid JSON leaf")
            return {"тип": "нет", "реплики": []}
        return {"тип": "диалог", "реплики": [{"кто": "c01", "текст": "ответ"}]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    scene = {"номер": 1, "id_плана": ["P1", "P2"], "персонажи": ["c01"], "сцена": "два пункта"}
    args = (SimpleNamespace(data_dir=tmp_path), "dialogues", scene, [("P1", "первый"), ("P2", "чужая речь")],
            {"P1": 1, "P2": 2}, {"c01": {"id": "c01"}}, "master")
    with pytest.raises(RuntimeError):
        await semantic.scene_dialogue(*args)
    fail = False
    _, speech = await semantic.scene_dialogue(*args)
    assert len(calls) == 4
    assert calls[0].startswith("P1: первый\nP2")
    assert calls[1] == "P1: первый"
    assert calls[2] == calls[3]
    assert speech["реплики"] == [{"кто": "c01", "текст": "ответ"}]


@pytest.mark.asyncio
async def test_dialogue_real_form_gate_merges_child_monologues(monkeypatch, tmp_path):
    setup(monkeypatch)

    async def ask(project, key, prompt, accompany):
        if "МАТЕРИАЛЫ:" in prompt:
            return {"ok": True, "problems": []}
        plan = json.loads(prompt)["ПЛАН"]
        if "P1" in plan and "P2" in plan:
            return {"тип": "broken", "реплики": []}
        code = "c01" if plan.startswith("P1") else "c02"
        return {"тип": "монолог", "реплики": [{"кто": code, "текст": "ответ"}]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    scene = {"номер": 1, "id_плана": ["P1", "P2"], "персонажи": ["c01", "c02"]}
    _, result = await semantic.scene_dialogue(
        SimpleNamespace(data_dir=tmp_path), "dialogues", scene, [("P1", "вопрос"), ("P2", "ответ")],
        {"P1": 1, "P2": 1}, {"c01": {"id": "c01"}, "c02": {"id": "c02"}}, "master")
    assert result["тип"] == "диалог"
    assert [row["кто"] for row in result["реплики"]] == ["c01", "c02"]


@pytest.mark.parametrize("scene", [
    {"событие": "Дверь открывается. Свет гаснет."},
    {"событие": "Краткий заголовок", "сцена": "Дверь открывается. Свет гаснет."},
])
def test_actorless_units_are_complete_events(scene):
    assert [unit["текст"] for unit in semantic.logic_units(scene, {})] == ["Дверь открывается.", "Свет гаснет."]
