from app.services.plan_cinema.background_sheets import SHEET_RULES
from app.services.plan_cinema.reference_declaration import declared_reference


def test_explicit_opposite_perspective_contract_overrides_legacy_label():
    original = {'reference_contract': 'untextured_geometry_v1', 'ready': True,
                'prompt': 'EXACTLY TWO horizontal frames. TWO OPPOSITE VIEWPOINTS OF ONE AND THE SAME LOCATION',
                'path': 'unchanged.png', 'sha256': 'unchanged'}
    result = declared_reference(original)
    assert result['layout'] == 'two_views_9x16'
    assert 'actual materials' in result['instruction']
    assert result['sha256'] == original['sha256']
    assert result['ready'] is True
    assert 'layout' not in original


def test_no_inference_without_both_explicit_markers():
    original = {'prompt': 'TWO OPPOSITE VIEWPOINTS', 'instruction': 'old'}
    assert declared_reference(original) is original


def test_sheet_does_not_override_shot_camera_or_claim_topdown():
    assert 'TOP-DOWN LAYOUT PLAN' not in SHEET_RULES
    assert 'every panel is an eye-level' not in SHEET_RULES
