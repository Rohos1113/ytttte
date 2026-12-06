import copy

import pytest

from app.services.plan_cinema.spatial_contract import SpatialContractError
from app.services.plan_cinema.spatial_identity import canonical_state_problems, make_spatial_image_prompt


@pytest.fixture
def registry():
    return [
        {"id": "c03", "имя": "Аделфус", "внешность": "Юноша", "одежда": "Рубаха", "voice_prompt": "SECRETVOICE", "правила": "SECRET RULES c99"},
        {"id": "c06", "имя": "Аделфус (вариация c03)", "внешность": "Синяки", "одежда": "Пыльная рубаха"},
        {"id": "c12", "имя": "Аделфус (вариация c03)", "внешность": "Юноша", "одежда": "Обмундирование"},
        {"id": "c07", "имя": "Друг", "внешность": "Высокий", "одежда": "Серая рубаха"},
    ]


@pytest.fixture
def passport():
    return {"id": "home", "revision": 1, "zones": [{"id": "north", "description": "Северная стена"}], "anchors": []}


@pytest.fixture
def shot():
    return {"план": "СРЕДНИЙ", "ракурс": "front", "высота": "глаза", "пространство": {
        "camera": {"zone": "north", "target": "c03", "axis_side": "A"}, "changes": [],
        "state": {"c03": {"zone": "north", "appearance": "c06", "pose": "Стоит", "holding": ["document"], "visible": True}},
    }}


def test_canonical_variation_is_one_person_with_all_visual_facts(shot, passport, registry):
    before = copy.deepcopy(shot)
    assert canonical_state_problems([shot], registry) == []
    prompt = make_spatial_image_prompt(shot, passport, registry)
    for fact in ("Камера", "north", "c03", "c06", "Стоит", "document", "Синяки", "Пыльная рубаха", "СРЕДНИЙ", "front", "глаза"):
        assert fact in prompt
    assert "SECRET" not in prompt
    assert shot == before


def test_hidden_variant_duplicate_rejected(shot, registry):
    shot["пространство"]["state"]["c06"] = {"zone": "north", "visible": False}
    assert any("canonical state key" in e for e in canonical_state_problems([shot], registry))


@pytest.mark.parametrize("appearance", ["c07", "c99", None, []])
def test_wrong_or_unknown_appearance_fails(shot, registry, appearance):
    shot["пространство"]["state"]["c03"]["appearance"] = appearance
    assert canonical_state_problems([shot], registry)


def test_unknown_coded_entity_fails_but_object_and_door_allowed(shot, registry):
    shot["пространство"]["state"].update({"door": {"zone": "north", "door": "open"}, "p01": {"zone": "north"}})
    assert canonical_state_problems([shot], registry) == []
    shot["пространство"]["state"]["c99"] = {"zone": "north"}
    assert canonical_state_problems([shot], registry)


def test_only_explicit_variation_name_not_rules_controls_identity(shot, registry):
    shot["пространство"]["state"]["c03"]["appearance"] = "c03"
    assert canonical_state_problems([shot], registry) == []
    registry[1]["имя"] = "Человек с правилами c03"
    shot["пространство"]["state"]["c03"]["appearance"] = "c06"
    assert canonical_state_problems([shot], registry)


def test_long_mandatory_prompt_raises_without_silent_clamp(shot, passport, registry):
    registry[1]["одежда"] = "Обязательная одежда " * 500
    with pytest.raises(SpatialContractError, match="exceeds limit"):
        make_spatial_image_prompt(shot, passport, registry)


def test_visual_only_excludes_voice_character_and_rules(shot, passport, registry):
    shot["пространство"]["state"]["c03"]["appearance"] = "c03"
    registry[0].update(характер="SECRETPERSONALITY", voice_id="SECRETID")
    prompt = make_spatial_image_prompt(shot, passport, registry)
    assert "SECRET" not in prompt
    assert "Юноша" in prompt and "Рубаха" in prompt


def test_hidden_people_not_in_image_prompt(shot, passport, registry):
    shot["пространство"]["state"]["c07"] = {"zone": "north", "visible": False, "holding": []}
    prompt = make_spatial_image_prompt(shot, passport, registry)
    assert "c07" not in prompt and "Высокий" not in prompt


def test_ambiguous_variation_and_chains_rejected(shot, registry):
    registry[1]["имя"] = "вариация c03; вариация c07"
    assert canonical_state_problems([shot], registry)
    registry[1]["имя"] = "вариация c12"
    assert canonical_state_problems([shot], registry)
