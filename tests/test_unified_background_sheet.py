"""The unified downstream must preserve view text and selected endpoint."""
from app.services.plan_cinema.background_sheets import _angle_text, location_sheets


def test_sheet_keeps_accepted_object_composition():
    text = 'Far table corner foreground-right; existing stove behind the table. EXACT_VIEW_END'
    attrs = {'background_plan_version': 2, 'виды': [{'id': 'v01', 'промт': text}]}
    assert text in location_sheets('f16', attrs)[0]['attrs']['промт']


def test_unified_end_context_preserves_its_framing_angle_and_focus():
    shot = {'_camera_source': 'shots.съемка', '_camera_state': 'конец', 'крупность': 'общий',
            'ракурс': {'горизонтальный': 'спереди'},
            'камера_начало': {'крупность': 'общий', 'положение': 'START_POINT'},
            'камера_конец': {'крупность': 'крупный', 'ракурс': {'горизонтальный': 'правый профиль'},
                             'положение': 'END_POINT', 'высота': 'глаза', 'цель': 'печь за плечом сына',
                             'фокус': 'END_FOCUS', 'видимые_персонажи': []}}
    result = _angle_text({}, shot)
    assert 'END_POINT' in result and 'START_POINT' not in result
    assert 'крупный' in result and 'правый профиль' in result and 'END_FOCUS' in result
    assert 'печь за плечом сына' in result
