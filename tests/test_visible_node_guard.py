"""Only explicitly visible appearances may be described as drawable people."""
import pytest

from app.services.plan_cinema.direct_prompt_node import finalize


def state():
    context = 'КОНТЕКСТ МИРА — НЕ СПИСОК ДЛЯ РИСОВАНИЯ. c03 у двери.\nКОНЕЦ КОНТЕКСТА МИРА.'
    exclusion = 'ИСКЛЮЧЕНИЕ ЛЮДЕЙ: вне кадра c03; не изображать.'
    return {'visible_characters': [{'code': 'c01', 'position': 'слева', 'visibility': 'лицо'}],
            'required_text': [context, exclusion],
            'shot_data': {'контекст_мира': context, 'исключения': exclusion}}


def test_offscreen_context_is_legal_but_extra_drawn_code_is_rejected():
    source = state()
    body = '\n'.join(source['required_text']) + '\nРИСОВАТЬ ТОЛЬКО: c01.'
    assert finalize(body, source, {}, '').startswith(body)
    with pytest.raises(ValueError, match='Лишние персонажи'):
        finalize(body + '\nc03 стоит по центру.', source, {}, '')
    with pytest.raises(ValueError, match='Лишние персонажи'):
        finalize(body + '\nc99 смотрит в камеру.', source, {}, '')
