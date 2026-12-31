"""Declared movement labels project independently from descriptive prose."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema import background_planning as bg
from app.services.plan_cinema.shot_camera import camera_plan_from_attrs
from tests.test_background_planning import answer, frame


def test_static_declared_prefix_accepts_empty_background_path_without_losing_actor_prose():
    source = frame()
    text = "Удержание позиции: камера неподвижна; отец делает шаг, сын поворачивается. Не наезд."
    source.attrs["кадры"][0]["съемка"]["движение"] = text
    before = copy.deepcopy(source.attrs)
    shots = bg.build_jobs([source], "{{ШОТЫ}}", ("test", "high"))[0]["shots"]
    assert bg.schema_problems(answer(shots), shots) == []
    movement = shots[0]["камера"]["движение"]
    assert movement["тип"] == "удержание позиции"
    assert movement["описание"] == text
    assert movement["траектория"] == "" and movement["начало"] == "" and movement["окончание"] == ""
    assert source.attrs == before


@pytest.mark.parametrize("text,expected", [
    ("Горизонтальная панорама: от двери к столу", "горизонтальная панорама"),
    (" НАЕЗД : камера приближается", "наезд"),
    ("Камера неподвижна, удержание позиции, а отец идёт", "Камера неподвижна, удержание позиции, а отец идёт"),
    ("Неизвестный тип: удержание позиции", "Неизвестный тип: удержание позиции"),
    ("удержание позиции", "удержание позиции"),
])
def test_only_explicit_recognized_type_prefix_is_normalized(text, expected):
    source = frame()
    source.attrs["кадры"][0]["съемка"]["движение"] = text
    movement = camera_plan_from_attrs(source.attrs)["шоты"][0]["движение"]
    assert movement["тип"] == expected
    assert movement["описание"] == text
