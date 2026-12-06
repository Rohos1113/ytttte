"""Optical values keep their roles and priority, not a bag of unlabelled strings."""
from __future__ import annotations

import pytest

from app.services.plan_cinema import direct_prompt_node as node
from app.services.plan_cinema import direct_shot_prompts as compiler
from tests.test_direct_shot_prompts import TEMPLATE, data


def test_camera_roles_bound_to_exact_source_and_first_in_both_phase_bases():
    shot, attrs, characters, location = data()
    shot["съемка"]["задача"] = "Основной участник для ракурса — мать; показать вопрос."
    shot["эмоции"] = "правый профиль — текст в контексте, не роль камеры"
    shot["съемка"]["начало"]["ракурс"]["горизонтальный"] = "правый профиль"
    shot["съемка"]["конец"]["ракурс"]["горизонтальный"] = "со спины"
    value = compiler.build_card(shot, attrs, characters, location, TEMPLATE, metadata_only=True)["image_prompt_v2"]
    assert value["status"] == "ready", value["reasons"]
    for phase, source in (("start", "начало"), ("end", "конец")):
        state = value[phase]
        optics = state["shot_data"]["оптика_шота"]
        assert optics in state["required_text"]
        for key, label in (("точка", "Точка: "), ("высота", "Высота: "), ("план", "План: "), ("направление", "Направление/видимое окружение: "), ("фокус", "Фокус: ")):
            assert label + shot["съемка"][source][key] in optics
        for axis in ("горизонтальный", "вертикальный", "показ"):
            assert "Ракурс субъекта " + axis + ": " + shot["съемка"][source]["ракурс"][axis] in optics
        assert "Задача/субъект: " + shot["съемка"]["задача"] in optics
        basis = node._prompt_basis(state, phase)
        assert basis.index(optics) < basis.index("Персонажи в кадре") and basis.count(optics) == 1
        assert "КОНТЕКСТ МИРА" not in basis
        assert "КОНТЕКСТ ЛОКАЦИИ" not in basis
        final = node.finalize(basis, state, {}, "")
        assert "Image 1" in final and "не камера/кадрирование" in final
        with pytest.raises(ValueError, match="опустил обязательные"):
            node.finalize(basis.replace("Ракурс субъекта горизонтальный:", "Положение мебели:"), state, {}, "")
        row = {"промт_картинки": basis if phase == "start" else "unused", "промт_картинки_конец": basis if phase == "end" else "unused"}
        # Isolate one phase without changing its physical source.
        contract = {"start": state, "end": None} if phase == "start" else {"start": {"required_text": [], "visible_characters": []}, "end": state}
        if phase == "start":
            row.pop("промт_картинки_конец")
        node.validate_prompt_row(row, {"image_prompt_v2": contract})
        field = "промт_картинки" if phase == "start" else "промт_картинки_конец"
        row[field] += "\nКамера как на референсе."
        with pytest.raises(ValueError, match="неизменяемой основе"):
            node.validate_prompt_row(row, {"image_prompt_v2": contract})


def test_missing_principal_is_not_invented_and_reference_inventory_not_visibility():
    shot, attrs, characters, location = data()
    shot["съемка"]["задача"] = "Показать стол и письмо."
    description = "Один стол и два шкафа."
    attrs["паспорт_локации"]["description"] = description
    state = compiler.build_card(shot, attrs, characters, location, TEMPLATE, metadata_only=True)["image_prompt_v2"]["start"]
    optics = state["shot_data"]["оптика_шота"]
    assert "Задача/субъект: Показать стол и письмо." in optics
    assert "основной участник" not in optics.lower()
    assert "шкаф" not in optics
    assert state["shot_data"]["геометрия_локации"] == ""
    assert description not in node._prompt_basis(state, "frame")
