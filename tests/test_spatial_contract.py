import copy

import pytest

from app.services.plan_cinema.spatial_contract import (
    SpatialContractError,
    materialize_spatial_shots,
    render_spatial_composition,
    validate_passport,
    validate_spatial_shots,
)


@pytest.fixture
def passport():
    return {"id": "room", "revision": 1, "zones": [
        {"id": "entry", "description": "У входа"},
        {"id": "table", "description": "Возле стола"},
    ], "anchors": [{"id": "door", "zone": "entry", "description": "Входная дверь"}]}


def change(entity, field, old, new):
    return {"entity": entity, "field": field, "from": old, "to": new, "action": "Явный переход"}


def shot(changes=None, **camera):
    return {"id": "S1-K1", "пространство": {
        "camera": {"zone": "entry", "target": "table", "axis_side": "south", **camera},
        "changes": changes or [],
    }}


def test_materializes_inherited_state_and_renders_instant(passport):
    shots = [shot([
        change("c03", "zone", None, "entry"), change("c03", "visible", None, True),
        change("c03", "appearance", None, "c06"), change("c03", "holding", None, ["p01"]),
    ]), shot([change("c03", "zone", "entry", "table"), change("c03", "pose", None, "Стоит")])]
    original = copy.deepcopy(shots)
    result = materialize_spatial_shots(shots, passport)
    assert result[0]["пространство"]["state"]["c03"]["zone"] == "entry"
    assert result[1]["пространство"]["state"]["c03"] == {
        "zone": "table", "visible": True, "appearance": "c06", "holding": ["p01"], "pose": "Стоит",
    }
    text = render_spatial_composition(result[1], passport)
    assert "Камера: entry" in text and "поза: Стоит" in text and "внешность: c06" in text
    assert "Явный переход" not in text
    assert shots == original
    result[1]["пространство"]["state"]["c03"]["holding"].clear()
    assert result[0]["пространство"]["state"]["c03"]["holding"] == ["p01"]


@pytest.mark.parametrize("mutation", [
    lambda p: p.update(revision=True),
    lambda p: p.update(zones=[]),
    lambda p: p["zones"].append({"id": "entry", "description": "duplicate"}),
    lambda p: p["anchors"][0].update(zone="missing"),
    lambda p: p["anchors"][0].update(id="table"),
])
def test_invalid_passports(passport, mutation):
    mutation(passport)
    assert validate_passport(passport)
    assert validate_spatial_shots([], passport)


@pytest.mark.parametrize("bad", [
    shot([change("c01", "zone", "table", "entry")]),
    shot([change("c01", "zone", None, "unknown")]),
    shot([change("c01", "pose", None, "Стоит")]),
    shot([change("door", "zone", None, "table")]),
    shot(zone="unknown"), shot(target="unknown"), shot(axis_side=""),
    {"пространство": {"camera": {}, "changes": [{}]}},
])
def test_invalid_changes_and_camera_fail_closed(passport, bad):
    assert validate_spatial_shots([bad], passport)
    with pytest.raises(SpatialContractError):
        materialize_spatial_shots([bad], passport)


def test_provided_state_cannot_overwrite_inherited_state(passport):
    initial = {"c01": {"zone": "entry", "holding": []}}
    s = shot()
    s["пространство"]["state"] = {"c01": {"zone": "table", "holding": []}}
    assert any("supplied state" in e for e in validate_spatial_shots([s], passport, initial))
    assert initial["c01"]["zone"] == "entry"
    boolean_state = {"c01": {"zone": "entry", "visible": True}}
    s = shot()
    s["пространство"]["state"] = {"c01": {"zone": "entry", "visible": 1}}
    assert any("visible must be boolean" in e for e in validate_spatial_shots([s], passport, boolean_state))


def test_transfer_checks_final_unique_ownership_not_change_order(passport):
    initial = {"c01": {"zone": "entry", "holding": ["p01"]}, "c02": {"zone": "table", "holding": []}}
    transfer = shot([change("c02", "holding", [], ["p01"]), change("c01", "holding", ["p01"], [])])
    assert validate_spatial_shots([transfer], passport, initial) == []
    duplicate = shot([change("c02", "holding", [], ["p01"])])
    assert any("held by both" in e for e in validate_spatial_shots([duplicate], passport, initial))


def test_axis_flip_needs_explicit_camera_transition(passport):
    assert any("axis_side flip" in e for e in validate_spatial_shots([shot(), shot(axis_side="north")], passport))
    assert validate_spatial_shots([shot(), shot(axis_side="north", transition="Камера проходит через нейтральный план")], passport) == []


def test_invisible_entity_keeps_valid_offscreen_zone_not_rendered(passport):
    result = materialize_spatial_shots([shot()], passport, {"c01": {"zone": "entry", "visible": False}})
    assert "c01:" not in render_spatial_composition(result[0], passport)
    assert validate_spatial_shots([shot(target="c01")], passport, {"c01": {"zone": "entry", "visible": False}})


def test_anchor_and_entity_targets_resolve(passport):
    initial = {"c01": {"zone": "table", "visible": True}}
    for target in ("entry", "door", "c01"):
        assert validate_spatial_shots([shot(target=target)], passport, initial) == []


def test_empty_action_and_bool_visible_rejected(passport):
    s = shot([change("c01", "zone", None, "entry")])
    s["пространство"]["changes"][0]["action"] = ""
    assert validate_spatial_shots([s], passport)
    assert validate_spatial_shots([shot()], passport, {"c01": {"zone": "entry", "visible": 1}})
