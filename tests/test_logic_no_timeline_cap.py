"""Pure regression: timeline length is not a validity criterion for scene Logic.

Load only the real validator and its direct pure dependencies; no app bootstrap,
settings, database or model calls. Other semantic guards remain authoritative.
"""

import ast
import copy
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "app/services/plan_cinema/nodes.py"


def _validator():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    functions = {"_logic_problems", "_norm_low"}
    constants = {"_LOGIC_MOVE_RE", "_LOGIC_DISPLACE_RE"}
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in functions:
            selected.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id in constants for target in targets):
                selected.append(node)
    namespace = {"re": re, "Any": Any, "Mapping": Mapping, "Sequence": Sequence}
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(SOURCE), "exec"), namespace)
    assert functions <= namespace.keys()
    return namespace["_logic_problems"]


def _valid_logic(action_count, speech_count=0):
    place = "у западной стороны стола"
    pose = "сидит прямо; кисти на коленях"
    payload = {
        "начальное_состояние": [{
            "код": "c01", "место": place, "поза": pose,
            "держит": [], "занятие": "слушает сигнал",
        }],
        "входы": [],
        "таймлайн": [],
    }
    lines = [{"кто": "c01", "текст": f"Исходная реплика {index}"}
             for index in range(1, speech_count + 1)]
    for index in range(1, action_count + speech_count + 1):
        speaking = index > action_count
        raised = bool(index % 2) if not speaking else bool(action_count % 2)
        current_pose = "сидит прямо; правая кисть поднята" if raised else pose
        payload["таймлайн"].append({
            "порядок": index, "код": "c01",
            "реплика": index - action_count if speaking else None,
            "что_делает": "Произносит исходную реплику" if speaking else "Отвечает кистью на очередной сигнал",
            "причина": "Пришла очередь исходной реплики" if speaking else "Прозвучал очередной сигнал",
            "движение": None if speaking else ("поднимает правую кисть" if raised else "опускает правую кисть"),
            "место_после": place, "поза_после": current_pose, "держит_после": [],
        })
    return payload, lines


@pytest.mark.parametrize("action_count,speech_count", [(1, 0), (17, 0), (40, 0), (20, 31), (80, 5)])
def test_valid_logic_has_no_timeline_length_budget(action_count, speech_count):
    payload, lines = _valid_logic(action_count, speech_count)
    assert _validator()(payload, {"c01"}, lines) == []


@pytest.mark.parametrize("fault", ["missing_cause", "unknown_actor", "wrong_order", "teleport", "missing_reply"])
def test_removing_length_budget_keeps_other_logic_guards(fault):
    payload, lines = _valid_logic(1, 2)
    payload = copy.deepcopy(payload)
    if fault == "missing_cause":
        payload["таймлайн"][0]["причина"] = ""
        expected = "нет причины"
    elif fault == "unknown_actor":
        payload["таймлайн"][0]["код"] = "c99"
        expected = "нет в реестре"
    elif fault == "wrong_order":
        payload["таймлайн"][0]["порядок"] = 2
        expected = "порядок"
    elif fault == "teleport":
        payload["таймлайн"][1]["место_после"] = "у восточной стены"
        expected = "без движения"
    else:
        payload["таймлайн"].pop()
        expected = "реплик в таймлайне"
    assert any(expected in problem for problem in _validator()(payload, {"c01"}, lines))
