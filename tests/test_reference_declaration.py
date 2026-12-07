import pytest

from app.services.plan_cinema.background_sheets import SHEET_RULES
from app.services.plan_cinema.reference_declaration import declared_reference


@pytest.mark.parametrize('prompt', [
    'EXACTLY TWO opposite perspective views stacked vertically of one location. Full colour, finished materials.',
    'TWO OPPOSITE PERSPECTIVE VIEWS, upper and lower, of the same location.',
])
def test_common_finished_two_view_declaration_normalizes_new_contract(prompt):
    original = {'prompt': prompt, 'reference_contract': 'untextured_geometry_v1', 'ready': True}
    result = declared_reference(original)
    assert result['layout'] == 'two_views_9x16'
    assert result['reference_contract'] == 'location_opposite_views_v1'
    from app.services.plan_cinema.location_reference_policy import LOCATION_REFERENCE_INSTRUCTION
    assert result['instruction'] == LOCATION_REFERENCE_INSTRUCTION
    assert original['reference_contract'] == 'untextured_geometry_v1'


def test_explicit_new_layout_uses_current_instruction_and_keeps_orientation():
    result = declared_reference({'layout': 'two_views_9x16', 'ready': True,
                                 'view_orientations': {'upper': 'south', 'lower': 'north'},
                                 'instruction': 'old geometry-only placeholders'})
    assert result['reference_contract'] == 'location_opposite_views_v1'
    assert result['view_orientations'] == {'upper': 'south', 'lower': 'north'}
    assert 'placeholders' not in result['instruction']


@pytest.mark.parametrize('prompt', [
    'EXACTLY TWO horizontal frames. TWO OPPOSITE VIEWPOINTS. White clay, untextured geometry only.',
    'TOP-DOWN LAYOUT PLAN, 2x2 clay geometry-only contact sheet.',
])
def test_old_clay_or_plan_is_not_ready_as_current_reference(prompt):
    result = declared_reference({'prompt': prompt, 'reference_contract': 'untextured_geometry_v1', 'ready': True})
    assert result['ready'] is False
    assert result.get('reference_contract') != 'location_opposite_views_v1'



def test_explicit_opposite_perspective_contract_overrides_legacy_label():
    original = {'reference_contract': 'untextured_geometry_v1', 'ready': True,
                'prompt': 'EXACTLY TWO horizontal frames. TWO OPPOSITE VIEWPOINTS OF ONE AND THE SAME LOCATION',
                'path': 'unchanged.png', 'sha256': 'unchanged'}
    result = declared_reference(original)
    assert result['layout'] == 'two_views_9x16'
    from app.services.plan_cinema.location_reference_policy import LOCATION_REFERENCE_INSTRUCTION
    assert result['instruction'] == LOCATION_REFERENCE_INSTRUCTION
    assert result['sha256'] == original['sha256']
    assert result['ready'] is True
    assert 'layout' not in original


def test_current_producer_prompt_is_self_describing_without_manifest_metadata():
    from app.services.plan_cinema.location_reference_policy import build_location_prompt
    prompt = build_location_prompt({'id': 'room', 'description': 'Finished timber room'}, 'Timber room')
    result = declared_reference({'prompt': prompt, 'sha256': '0' * 64, 'ready': True})
    assert result['reference_contract'] == 'location_opposite_views_v1'
    assert result['view_orientations'] == {'upper': 'north', 'lower': 'south'}


def test_no_inference_without_both_explicit_markers():
    original = {'prompt': 'TWO OPPOSITE VIEWPOINTS', 'instruction': 'old'}
    assert declared_reference(original) is original


def test_sheet_does_not_override_shot_camera_or_claim_topdown():
    assert 'TOP-DOWN LAYOUT PLAN' not in SHEET_RULES
    assert 'every panel is an eye-level' not in SHEET_RULES
