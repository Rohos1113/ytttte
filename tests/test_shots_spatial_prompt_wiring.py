"""Prompt wiring regressions: real saved Logic must reach the Shots planner intact."""
import copy
import json
from pathlib import Path

import pytest

from app.services.plan_cinema import nodes


@pytest.mark.asyncio
async def test_planner_passes_saved_logic_and_spatial_scene_without_regenerating(monkeypatch):
    logic = {"начальное_состояние": [{"код": "c04", "место": "у сортировочного стола"}],
             "таймлайн": [{"порядок": 1, "код": "c03", "что_делает": "подходит к хозяину"}]}
    scene = {"id": "saved-scene-uuid", "номер": 2, "место": "Магазин",
             "паспорт_локации": {"description": "Стол слева, прилавок справа"},
             "начальное_состояние": {}}
    speech = {"реплики": [{"кто": "c03", "текст": "Возьмите меня на работу."}]}
    before = copy.deepcopy((logic, scene, speech))
    captured = {}
    monkeypatch.setattr(nodes, "_read_master", lambda *_: "{{ЛОГИКА}}\n---\n{{СЦЕНА}}\n---\n{{РЕЧЬ}}\n{{РЕЕСТР}}")

    async def ask(project, node_key, prompt, accompanying):
        captured.update(prompt=prompt, accompanying=accompanying)
        return {"ops": [{"frame_uuid": scene["id"], "fields": {"кадры": [{
            "id": "S2-K1", "кто_где": "Аделфус (c03) — в шаге от стола",
            "позы": "стоит", "действие": "обращается к хозяину", "реплики_ids": [1],
        }]}}]}

    monkeypatch.setattr(nodes, "_ask_json", ask)
    attempt = await nodes._plan_scene_shots(object(), "n_excel_gpt_pk_shots", scene, speech,
                                           {}, registry=[], logic=logic)
    transmitted_logic, transmitted_scene, _ = captured["prompt"].split("\n---\n", 2)
    assert json.loads(transmitted_logic) == logic
    assert json.loads(transmitted_scene) == scene
    assert (logic, scene, speech) == before
    assert attempt.kadry[0]["кто_где"] == "Аделфус (c03) — в шаге от стола"
    assert "СТАРТ ДО действия" in captured["accompanying"]
    assert "перед/за/слева/справа" in captured["accompanying"]
    assert "Объединяй непрерывный разговор" not in captured["accompanying"]
    assert "перебивка или последствие" in captured["accompanying"]
    assert "совместный диалог" in captured["accompanying"]
    assert "не своди взаимодействие к одному обязательному лицу" in captured["accompanying"]


def test_spatial_prompt_owns_staging_and_keeps_start_identity_and_terminal_rules():
    master = (Path(__file__).resolve().parents[1] /
              "templates/node_groups/plan_cinema/scenes_to_frames_plan_ru.md").read_text(encoding="utf-8")
    for rule in ["нода Шотов", "СПЕРЕДИ", "СЗАДИ", "СЛЕВА", "СПРАВА", "расстояние",
                 "не камеры", "КОРПУСА", "голову/взгляд", "СТАРТ", "appearance",
                 "Фиксация результата", "реплики_ids"]:
        assert rule in master
    assert "одно выбранное мгновение" not in master


def test_role_reference_preserves_staging_without_weakening_the_validator():
    from app.services.plan_cinema.staging_lock import check_staging_lock

    registry = [{"id": "c01", "имя": "Отец Аделфуса"}, {"id": "c03", "имя": "Аделфус"}]
    father = "Отец Аделфуса (c01) — у южного торца стола; спереди стол в полушаге."
    poses = "Отец Аделфуса (c01) — стоит корпусом на восток; руки свободны. Аделфус (c03) — стоит."
    first = {"id": "S3-K1", "кто_где": father + " Аделфус (c03) — у тумбы; справа отец в шаге.",
             "позы": poses, "пространство": {"changes": []}}
    second = {"id": "S3-K2", "кто_где": "Аделфус (c03) — у угла стола; спереди отец в шаге. " + father,
              "позы": poses,
              "пространство": {"changes": [{"entity": "c03", "field": "zone"}]}}
    assert check_staging_lock([first, second], registry) == []
    ambiguous = copy.deepcopy(second)
    ambiguous["кто_где"] = ambiguous["кто_где"].replace("спереди отец", "спереди Отец Аделфуса (c01)")
    problems = check_staging_lock([first, ambiguous], registry)
    assert len(problems) == 1 and "положение c01 изменено" in problems[0]
    teleported = copy.deepcopy(second)
    teleported["кто_где"] = teleported["кто_где"].replace("у южного торца стола", "у северного торца стола")
    assert any("положение c01 изменено" in issue for issue in check_staging_lock([first, teleported], registry))


def test_spatial_prompt_covers_along_edge_references_and_body_turns():
    master = (Path(__file__).resolve().parents[1] /
              "templates/node_groups/plan_cinema/scenes_to_frames_plan_ru.md").read_text(encoding="utf-8")
    for rule in ["смещение вдоль его края", "без повторного полного имени и кода",
                 "явно поверни корпус", "не копируй служебные"]:
        assert rule in master
