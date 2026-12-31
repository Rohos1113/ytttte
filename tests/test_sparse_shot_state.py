"""Persist only initial facts and real transitions; hydrate in memory for consumers."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema.shot_endpoint_state import endpoint_shot
from app.services.plan_cinema.shot_state import compact_shots, hydrate_shots, sparse_shot_problems


def change(before="У стола", after="У двери"):
    return {"entity": "c01", "field": "zone", "from": before, "to": after, "action": "Подошёл к двери"}


def sparse():
    return [
        {"id": "S1-K1", "пространство": {"initial": {"c01": {"zone": "У стола", "pose": "Стоит", "holding": [], "visible": True}}, "changes": []},
         "съемка": {"стык": {"следующий": "S1-K2", "тип": "склейка"}}},
        {"id": "S1-K2", "пространство": {"initial": {}, "changes": [change()]}, "кто_где": "c01 у двери", "позы": "c01 стоит",
         "anchor": True, "съемка": {"стык": {"следующий": None, "тип": "конец сцены"}}},
    ]


def test_fresh_sparse_response_is_valid_without_mutation():
    rows = sparse()
    before = copy.deepcopy(rows)
    assert sparse_shot_problems(rows) == []
    assert rows == before


@pytest.mark.parametrize("fault", ["state", "missing_initial", "extra_key", "bad_initial", "bad_changes"])
def test_fresh_response_rejects_invalid_wire_structure(fault):
    rows = sparse()
    space = rows[1]["пространство"]
    if fault == "state":
        space["state"] = {"c01": {"zone": "У двери"}}
    elif fault == "missing_initial":
        del space["initial"]
    elif fault == "extra_key":
        space["notes"] = "Not storage"
    elif fault == "bad_initial":
        space["initial"] = []
    else:
        space["changes"] = {}
    assert sparse_shot_problems(rows)


def test_compact_roundtrip_has_no_state_no_fake_init_changes_and_no_mutation():
    rows = sparse()
    before = copy.deepcopy(rows)
    hydrated = hydrate_shots(rows)
    assert rows == before
    assert hydrated[0]["пространство"]["state"]["c01"]["zone"] == "У стола"
    assert hydrated[1]["пространство"]["state"]["c01"]["zone"] == "У двери"
    assert compact_shots(hydrated) == rows
    assert all("state" not in row["пространство"] for row in compact_shots(hydrated))


def test_legacy_null_initialisation_becomes_initial_without_action_event():
    rows = sparse()
    rows[0]["пространство"] = {"state": {"c01": {"zone": "У стола"}}, "changes": [change(None, "У стола")]}
    result = compact_shots(rows)
    assert result[0]["пространство"] == {"initial": {"c01": {"zone": "У стола"}}, "changes": []}
    assert result[1]["пространство"]["changes"] == [change()]


def test_legacy_snapshot_preserves_facts_without_overwriting_explicit_changes():
    rows = sparse()
    hydrated = hydrate_shots(rows)
    for row in hydrated:
        del row["пространство"]["initial"]
    assert compact_shots(hydrated) == rows
    hydrated[1]["пространство"]["state"]["c01"]["zone"] = "Выдуманная зона"
    assert compact_shots(hydrated) == rows
    hydrated[1]["пространство"]["state"]["c01"]["pose"] = "Сидит у двери"
    compacted = compact_shots(hydrated)
    assert compacted[1]["пространство"]["initial"] == {"c01": {"pose": "Сидит у двери"}}
    assert hydrate_shots(compacted)[1]["пространство"]["state"]["c01"]["pose"] == "Сидит у двери"


@pytest.mark.parametrize("fault", ["no_op", "wrong_from", "conflicting_initial", "null_overwrite", "duplicate_field"])
def test_semantic_state_differences_are_accepted_and_survive_roundtrip(fault):
    rows = sparse()
    if fault == "no_op":
        rows[1]["пространство"]["changes"][0]["to"] = "У стола"
    elif fault == "wrong_from":
        rows[1]["пространство"]["changes"][0]["from"] = "В другом месте"
    elif fault == "conflicting_initial":
        # Повтор известного факта с ДРУГИМ значением противоречит состоянию.
        rows[1]["пространство"]["initial"] = {"c01": {"zone": "В другом месте"}}
    elif fault == "null_overwrite":
        rows[1]["пространство"]["changes"][0]["from"] = None
    else:
        rows[1]["пространство"]["changes"].append(change("У двери", "У окна"))
    before = copy.deepcopy(rows)
    assert sparse_shot_problems(rows) == []
    compacted = compact_shots(rows)
    hydrated = hydrate_shots(compacted)
    expected = "У стола" if fault == "no_op" else "У окна" if fault == "duplicate_field" else "У двери"
    assert hydrated[1]["пространство"]["state"]["c01"]["zone"] == expected
    assert rows == before
    if fault != "null_overwrite":
        assert compacted[1]["пространство"]["changes"] == rows[1]["пространство"]["changes"]


@pytest.mark.parametrize("fault", ["unknown_field", "no_action", "bad_source", "bad_target"])
def test_invalid_transition_structure_is_still_rejected(fault):
    rows = sparse()
    transition = rows[1]["пространство"]["changes"][0]
    if fault == "unknown_field":
        transition["field"] = "mood"
    elif fault == "no_action":
        transition["action"] = ""
    elif fault == "bad_source":
        transition["from"] = []
    else:
        transition["to"] = []
    assert sparse_shot_problems(rows)
    with pytest.raises(ValueError):
        hydrate_shots(rows)


@pytest.mark.parametrize("source", ["initial", "state"])
def test_updated_facts_without_transition_survive_sparse_materialization(source):
    rows = sparse()
    rows[1]["пространство"]["changes"] = []
    rows[1]["пространство"][source] = {"c01": {"zone": "У окна", "pose": "Сидит"}}
    before = copy.deepcopy(rows)
    compacted = compact_shots(rows)
    assert compacted[1]["пространство"]["initial"] == {"c01": {"zone": "У окна", "pose": "Сидит"}}
    hydrated = hydrate_shots(compacted)
    assert hydrated[1]["пространство"]["state"]["c01"] == {
        "zone": "У окна", "pose": "Сидит", "holding": [], "visible": True,
    }
    assert rows == before


def test_identical_initial_restatement_is_not_an_error():
    """Повтор того же факта в следующем шоте — подтверждение, а не отказ."""
    rows = sparse()
    rows[1]["пространство"]["initial"] = {"c01": {"zone": "У стола"}}
    hydrated = hydrate_shots(rows)
    assert hydrated[1]["пространство"]["state"]["c01"]["zone"] == "У двери"


def test_scene_initial_is_reused_without_third_copy():
    rows = sparse()
    initial = rows[0]["пространство"].pop("initial")
    assert compact_shots(rows, initial)[0]["пространство"]["initial"] == {}
    assert hydrate_shots(rows, initial)[1]["пространство"]["state"]["c01"]["zone"] == "У двери"


def test_new_person_enters_via_initial_not_fake_change():
    rows = sparse()
    rows[1]["пространство"]["initial"] = {"c02": {"zone": "На пороге", "pose": "Стоит"}}
    hydrated = hydrate_shots(rows)
    assert "c02" not in hydrated[0]["пространство"]["state"]
    assert hydrated[1]["пространство"]["state"]["c02"]["zone"] == "На пороге"


def test_legacy_known_null_init_is_removed_instead_of_persisted_as_action():
    rows = sparse()
    initial = copy.deepcopy(rows[0]["пространство"]["initial"])
    rows[0]["пространство"] = {"state": initial, "changes": [change(None, "У стола")]}
    compact = compact_shots(rows, initial)
    assert compact[0]["пространство"] == {"initial": {}, "changes": []}


def test_one_picture_start_is_valid_but_end_is_not_defined():
    rows = sparse()
    rows[0]["съемка"]["точность"] = "одна картинка"
    attrs = {"кадры": rows}
    start = endpoint_shot(rows[0], attrs, "начало")
    assert start["пространство"]["state"]["c01"]["zone"] == "У стола"
    with pytest.raises(ValueError, match="END не предусмотрен: одна картинка"):
        endpoint_shot(rows[0], attrs, "конец")


def test_new_person_initial_is_visible_in_previous_end_runtime():
    rows = sparse()
    rows[1]["пространство"]["initial"] = {"c02": {"zone": "На пороге", "pose": "Стоит"}}
    result = endpoint_shot(rows[0], {"кадры": rows}, "конец")
    assert result["пространство"]["state"]["c02"]["zone"] == "На пороге"


def test_sparse_endpoint_runtime_hydrates_start_and_end_without_persisting():
    rows = sparse()
    original = copy.deepcopy(rows)
    final = hydrate_shots(rows)[-1]["пространство"]["state"]
    attrs = {"кадры": rows, "конечное_состояние": final}
    start = endpoint_shot(rows[0], attrs, "начало")
    end = endpoint_shot(rows[0], attrs, "конец")
    last = endpoint_shot(rows[-1], attrs, "конец")
    assert start["пространство"]["state"]["c01"]["zone"] == "У стола"
    assert end["пространство"]["state"]["c01"]["zone"] == "У двери"
    assert last["пространство"]["state"] == final
    assert rows == original
