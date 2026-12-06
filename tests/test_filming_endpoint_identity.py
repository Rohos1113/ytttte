"""Unchanged filming endpoints must be byte-for-byte equal, not paraphrased."""
import copy

import pytest

from app.services.plan_cinema.shot_filming import filming_problems
from tests.test_shot_filming import REGISTRY, shot


def pair():
    first, second = shot("S1-K1", "S1-K2"), shot("S1-K2")
    for row in (first, second):
        row["пространство"] = {"initial": {}, "changes": []}
        row["съемка"]["изменения"] = {}
    return [first, second]


@pytest.mark.parametrize("field,value", [
    ("точка", "Между окном и дверью"),
    ("высота", "На высоте глаз"),
    ("направление", "На север к столу"),
    ("фокус", "Три лица в резкости, дальний план мягкий"),
])
def test_stationary_unchanged_world_rejects_paraphrases(field, value):
    rows = pair()
    rows[0]["съемка"]["конец"][field] = value
    assert any("дословно" in issue for issue in filming_problems(rows, REGISTRY))


def test_unchanged_endpoints_pass_without_mutation():
    rows = pair()
    previous = copy.deepcopy(rows)
    assert filming_problems(rows, REGISTRY) == []
    assert rows == previous


def test_physical_change_can_change_optical_projection_without_moving_camera():
    rows = pair()
    rows[1]["пространство"]["changes"] = [{"entity": "c03", "field": "pose", "from": "стоит", "to": "сидит", "action": "Сын сел в прошлом шоте"}]
    rows[0]["съемка"]["изменения"] = {"ракурс": "Сын поворачивается от камеры в действии"}
    rows[0]["съемка"]["конец"]["ракурс"]["горизонтальный"] = "со спины"
    assert filming_problems(rows, REGISTRY) == []


def test_actor_change_does_not_allow_stationary_camera_point_to_be_paraphrased():
    rows = pair()
    rows[1]["пространство"]["changes"] = [{"entity": "c03", "field": "pose", "from": "стоит", "to": "сидит", "action": "Сын сел"}]
    rows[0]["съемка"]["конец"]["точка"] = "В просвете окна и двери"
    assert any("дословно" in issue for issue in filming_problems(rows, REGISTRY))


def test_explicit_camera_motion_can_change_endpoints():
    rows = pair()
    rows[0]["съемка"]["движение"] = "Проезд: от двери к столу, после реплики"
    rows[0]["съемка"]["изменения"] = {"точка": "Камера проезжает к столу"}
    rows[0]["съемка"]["конец"]["точка"] = "У южной стороны стола"
    assert filming_problems(rows, REGISTRY) == []


def test_last_unproven_endpoint_is_not_assumed_static():
    row = shot()
    row["пространство"] = {"initial": {}, "changes": []}
    row["съемка"]["конец"]["фокус"] = "Только письмо в резкости"
    assert filming_problems([row], REGISTRY) == []
