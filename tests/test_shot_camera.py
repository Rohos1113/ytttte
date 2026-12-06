"""Unified source: projection comes only from current Shots filming blocks."""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest

from app.services.plan_cinema.shot_camera import camera_plan_from_attrs, camera_plan_from_shots

spec = importlib.util.spec_from_file_location("filming_fixture", Path(__file__).with_name("test_shot_filming.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


def test_projection_has_independent_endpoints_and_no_invented_space_or_movement():
    shot = fixture.shot()
    shot["съемка"]["конец"].update(план="общий", фокус="Комната в резкости")
    shot["съемка"]["конец"]["ракурс"]["горизонтальный"] = "со спины"
    before = copy.deepcopy(shot)
    plan = camera_plan_from_shots([shot], fixture.REGISTRY)
    assert plan["source"] == "shots.съемка"
    assert len(plan["source_key"]) == 64
    row = plan["шоты"][0]
    assert row["крупность"] == row["камера_начало"]["крупность"] == "крупный"
    assert row["камера_конец"]["крупность"] == "общий"
    assert row["камера_конец"]["ракурс"]["горизонтальный"] == "со спины"
    assert row["камера_конец"]["фокус"] == "Комната в резкости"
    assert row["камера_начало"]["цель"] == shot["съемка"]["начало"]["направление"]
    assert row["камера_начало"]["видимое_пространство"] == ""
    assert row["движение"]["тип"] == shot["съемка"]["движение"]
    assert row["движение"]["траектория"] == ""
    assert shot == before


def test_attrs_never_uses_old_camera_even_if_matching_ids():
    shot = fixture.shot()
    attrs = {"кадры": [shot], "постановка_камеры": {"source_key": "old", "шоты": [{"shot_id": shot["id"], "крупность": "дальний"}]}}
    assert camera_plan_from_attrs(attrs)["шоты"][0]["крупность"] == "крупный"
    del shot["съемка"]
    with pytest.raises(ValueError, match="перезапустите Шоты"):
        camera_plan_from_attrs(attrs)


@pytest.mark.parametrize("attrs", [{}, {"кадры": []}, {"кадры": None}, {"постановка_камеры": {"шоты": []}}])
def test_missing_source_requires_shots_rerun(attrs):
    with pytest.raises(ValueError, match="перезапустите Шоты"):
        camera_plan_from_attrs(attrs)


def test_partial_filming_does_not_silently_publish_partial_coverage():
    rows = [fixture.shot("S1-K1", "S1-K2"), fixture.shot("S1-K2")]
    del rows[1]["съемка"]
    with pytest.raises(ValueError, match="перезапустите Шоты"):
        camera_plan_from_shots(rows)


def test_source_key_is_stable_and_changes_with_filming_or_mise_en_scene():
    rows = [fixture.shot()]
    key = camera_plan_from_shots(rows)["source_key"]
    assert camera_plan_from_shots(copy.deepcopy(rows))["source_key"] == key
    rows[0]["съемка"]["конец"]["фокус"] = "Новый фокус"
    assert camera_plan_from_shots(rows)["source_key"] != key
    key = camera_plan_from_shots(rows)["source_key"]
    rows[0]["кто_где"] += " Иной неподвижный ориентир."
    assert camera_plan_from_shots(rows)["source_key"] != key


def test_generated_output_does_not_invalidate_source_key():
    rows = [fixture.shot()]
    key = camera_plan_from_shots(rows)["source_key"]
    rows[0].update(image_prompt_v2={"status": "ready"}, промт_картинки="Compiled prompt", панель_фона=7)
    assert camera_plan_from_shots(rows)["source_key"] == key


def test_background_binding_publish_does_not_invalidate_filming_source_key():
    rows = [fixture.shot()]
    key = camera_plan_from_shots(rows)["source_key"]
    rows[0].update(фон="f07", фон_код="f07")
    assert camera_plan_from_shots(rows)["source_key"] == key
    rows[0].update(фон="f08", фон_код="f08")
    assert camera_plan_from_shots(rows)["source_key"] == key


def test_visible_empty_and_group_closeup_remain_supported():
    row = fixture.shot()
    row["съемка"]["конец"]["видимые"] = []
    plan = camera_plan_from_shots([row], fixture.REGISTRY)
    assert len(plan["шоты"][0]["камера_начало"]["видимые_персонажи"]) == 3
    assert plan["шоты"][0]["камера_конец"]["видимые_персонажи"] == []
