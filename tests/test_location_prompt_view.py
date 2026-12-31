"""Orientation uses explicit declarations or prior exact-byte evidence, never pixels."""
from __future__ import annotations

import pytest

from app.services.plan_cinema.location_prompt_view import (
    canonical_orientations,
    location_view_side,
    location_view_text,
)

SHA = "b5f9a378074719042daae0c8326437d2c914f9dd3af5455a8c2d850247555112"


def source(**extra):
    return {"layout": "two_views_9x16", "sha256": SHA, "prompt": "Upper frame at one end; lower frame at the opposite end.", **extra}


def test_actual_hash_has_preexisting_orientation_independent_of_project_or_code():
    assert canonical_orientations(source(code="f99", location_id="other"), strict=True) == {"upper": "north", "lower": "south"}


@pytest.mark.parametrize("direction,panel", [("north", "UPPER"), ("northwest", "UPPER"), ("северо-восток", "UPPER"), ("south", "LOWER"), ("southwest", "LOWER"), ("юго-восток", "LOWER")])
def test_current_camera_selects_matching_hemisphere_without_crop(direction, panel):
    text = location_view_text(source(), {"направление": direction}, strict=True)
    assert f"PRIMARY SOURCE: {panel} panel." in text
    assert "Full original image stays attached" in text
    assert "UPPER panel faces NORTH: screen-left=WEST, screen-right=EAST, far=NORTH, near=SOUTH" in text
    assert "LOWER panel faces SOUTH: screen-left=EAST, screen-right=WEST, far=SOUTH, near=NORTH" in text
    assert "do not prove any object's visibility" in text


@pytest.mark.parametrize("direction,left,right", [("east", "NORTH", "SOUTH"), ("west", "SOUTH", "NORTH")])
def test_lateral_camera_uses_both_views_and_its_own_projection(direction, left, right):
    text = location_view_text(source(), {"направление": direction}, strict=True)
    assert "Use BOTH upper and lower panels" in text
    assert "PRIMARY SOURCE" not in text
    assert f"Current camera faces {direction.upper()}: screen-left axis={left}, screen-right axis={right}" in text


@pytest.mark.parametrize("text", [
    "На север: мать слева; южный край стола. Северная перегородка",
    "На север: северо-западный угол комнаты остаётся позади",
    "На север; у южной стены дверь",
    "На север. В северо-западном углу буфет",
])
def test_only_leading_camera_clause_controls_view_not_landmark_cardinals(text):
    result = location_view_text(source(), {"направление": text}, strict=True)
    assert "PRIMARY SOURCE: UPPER" in result
    assert "Current camera faces NORTH:" in result


@pytest.mark.parametrize("direction,panel", [("east", "UPPER"), ("northeast", "UPPER"), ("southeast", "UPPER"), ("west", "LOWER"), ("northwest", "LOWER"), ("southwest", "LOWER")])
def test_east_west_reference_pair_selects_matching_axis_component(direction, panel):
    location = source(view_orientations={"upper": "east", "lower": "west"})
    result = location_view_text(location, {"направление": direction}, strict=True)
    assert f"PRIMARY SOURCE: {panel}" in result


def test_northwest_projection_does_not_inherit_north_panel_sides():
    text = location_view_text(source(), {"направление": "северо-запад"}, strict=True)
    assert "Current camera faces NORTHWEST: screen-left axis=SOUTHWEST, screen-right axis=NORTHEAST" in text


def test_unknown_hash_and_ungrounded_prompt_never_infer_from_room_objects():
    location = source(sha256="0" * 64, prompt="UPPER FRAME: camera at ONE END. LOWER FRAME: opposite. North bedrooms; entrance in south wall.")
    assert canonical_orientations(location) == {}
    assert location_view_text(location, {"направление": "north"}) == ""
    with pytest.raises(ValueError, match="not established"):
        location_view_text(location, {"направление": "north"}, strict=True)


def test_explicit_prompt_declaration_is_usable_without_registry():
    location = source(sha256="0" * 64, prompt="UPPER PANEL looks SOUTH toward entrance. LOWER FRAME: camera faces NORTH toward bedrooms.")
    assert canonical_orientations(location, strict=True) == {"upper": "south", "lower": "north"}
    assert "PRIMARY SOURCE: LOWER" in location_view_text(location, {"направление": "north"}, strict=True)


def test_explicit_metadata_is_supported_without_project_specific_branch():
    location = source(sha256="1" * 64, view_orientations={"upper": "north", "lower": "south"})
    assert canonical_orientations(location, strict=True) == {"upper": "north", "lower": "south"}


def test_empty_orientation_mapping_preserves_known_byte_bound_evidence():
    assert canonical_orientations(source(view_orientations={}), strict=True) == {'upper': 'north', 'lower': 'south'}


def test_empty_orientation_mapping_does_not_invent_unknown_directions():
    location = source(sha256='0' * 64, view_orientations={})
    assert canonical_orientations(location) == {}
    with pytest.raises(ValueError, match='not established'):
        canonical_orientations(location, strict=True)


def test_partial_nonempty_orientation_mapping_is_still_rejected():
    with pytest.raises(ValueError, match='requires upper/lower'):
        canonical_orientations(source(view_orientations={'upper': 'north'}), strict=True)


def test_conflicting_explicit_mapping_is_rejected():
    with pytest.raises(ValueError, match="opposite"):
        canonical_orientations(source(view_orientations={"upper": "north", "lower": "east"}), strict=True)


def test_unknown_camera_does_not_invent_direction():
    assert location_view_text(source(), {"ракурс": "сбоку", "направление": "на персонажа"}) == ""
    with pytest.raises(ValueError, match="not explicit"):
        location_view_text(source(), {"направление": "на персонажа"}, strict=True)


def test_node_projection_uses_plain_cardinal_descriptions_and_retains_all_axes():
    text = location_view_text(source(), {"направление": "северо-запад"}, strict=True, compact=True)
    assert "На верхнем изображении взгляд направлен на север: запад слева, восток справа, север в глубине, юг ближе к зрителю." in text
    assert "На нижнем изображении взгляд направлен на юг: восток слева, запад справа, юг в глубине, север ближе к зрителю." in text
    assert "Камера этого кадра смотрит на северо-запад: юго-запад слева, северо-восток справа, северо-запад в глубине, юго-восток ближе к камере." in text
    assert "Ориентир — верхнее изображение." in text
    assert "Стороны света сами по себе не определяют видимость, перекрытия и экранные места объектов." in text
    assert "Оси:" not in text and "N/W/E" not in text and "NW/SW/NE" not in text


def test_node_side_view_uses_both_reference_views_without_invented_primary():
    text = location_view_text(source(), {"направление": "восток"}, strict=True, compact=True)
    assert "Камера этого кадра смотрит на восток: север слева, юг справа, восток в глубине, запад ближе к камере." in text
    assert "Ориентиры — оба изображения; точного бокового вида среди них нет." in text


def test_camera_at_end_facing_declarations_do_not_need_known_hash():
    location = source(sha256='0' * 64, prompt=(
        'UPPER FRAME: Camera at the south end, facing north. '
        'LOWER FRAME: Camera at the north end, facing south.'))
    assert canonical_orientations(location, strict=True) == {'upper': 'north', 'lower': 'south'}


def test_panel_camera_position_without_facing_does_not_invent_orientation():
    location = source(sha256='0' * 64, prompt=(
        'UPPER FRAME: Camera at the south end. LOWER FRAME: Camera at the north end.'))
    with pytest.raises(ValueError, match='not established'):
        canonical_orientations(location, strict=True)


def test_topdown_reference_cannot_become_two_perspective_panels():
    assert location_view_text(source(layout="topdown"), {"направление": "north"}) == ""
    with pytest.raises(ValueError, match="not top-down"):
        location_view_text(source(layout="topdown"), {"направление": "north"}, strict=True)


@pytest.mark.parametrize("direction", [
    "На юг с отклонением к западу и небольшим наклоном вниз, через проход к двери.",
    "На персонажа у двери",
])
def test_compact_preserves_audited_views_when_camera_is_not_one_sector(direction):
    location = source(sha256="0" * 64, view_orientations={"upper": "north", "lower": "south"})
    text = location_view_text(location, {"направление": direction}, compact=True)
    assert "На верхнем изображении взгляд направлен на север" in text
    assert "На нижнем изображении взгляд направлен на юг" in text
    assert "Направление камеры этого кадра из Шота: " + direction in text
    assert "Камера этого кадра смотрит на" not in text
    assert "Ориентир —" not in text
    assert "точные экранные стороны не выводятся" in text


def test_compact_ungrounded_reference_still_does_not_invent_mapping():
    location = source(sha256="0" * 64, prompt="Unknown reference", view_orientations={})
    assert location_view_text(location, {"направление": "На юг с отклонением к западу"}, compact=True) == ""


@pytest.mark.parametrize("direction,side", [
    ("На север с небольшим отклонением к востоку", "north"),
    ("На север с отклонением к западу не более 20°", "north"),
    ("На юг с отклонением к западу до 20°", "south"),
    ("На юго-восток, к южной стене", "south"),
    ("На восток с небольшим отклонением к югу", "east"),
    ("На запад с небольшим отклонением к северу", "west"),
    ("По-прежнему на восток: помост остаётся слева", "east"),
    ("Вниз и на восток с небольшим отклонением к югу", "east"),
    ("К галактическому северу с наклоном вниз", "north"),
])
def test_side_inherits_leading_cardinal_with_small_offset(direction, side):
    location = source(view_orientations={"upper": "north", "lower": "south"})
    assert location_view_side(location, {"направление": direction}) == side


@pytest.mark.parametrize("direction", ["На персонажа у двери", "Вниз на рабочую поверхность", "В сторону"])
def test_side_does_not_guess_subject_or_non_directional_phrase(direction):
    location = source(view_orientations={"upper": "north", "lower": "south"})
    assert location_view_side(location, {"направление": direction}) is None
