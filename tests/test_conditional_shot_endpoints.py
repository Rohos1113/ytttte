"""Separate the beginning only when its important content is lost later."""
import copy
from pathlib import Path

from app.services.plan_cinema.shot_camera import camera_plan_from_shots
from app.services.plan_cinema.shot_filming import filming_problems
from tests.test_shot_filming import REGISTRY, shot


def single():
    row = shot()
    row['съемка']['точность'] = 'одна картинка'
    row['съемка'].pop('конец')
    return row


def test_process_single_has_no_end_or_change_map():
    row = single()
    before = copy.deepcopy(row)
    assert filming_problems([row], REGISTRY) == []
    assert row == before
    plan = camera_plan_from_shots([row], REGISTRY)
    assert plan['шоты'][0]['камера_конец'] is None


def test_single_rejects_even_identical_redundant_end():
    row = single()
    row['съемка']['конец'] = copy.deepcopy(row['съемка']['начало'])
    assert filming_problems([row], REGISTRY)


def test_pair_needs_reason_and_explicit_change_map():
    row = shot()
    row['съемка']['точность'] = 'старт/конец'
    assert filming_problems([row], REGISTRY)
    row['съемка']['причина_пары'] = 'Передача письма: до оно у отца, после — у сына'
    row['съемка']['изменения'] = {}
    assert filming_problems([row], REGISTRY) == []


def test_unknown_sampling_mode_is_invalid():
    row = single()
    row['съемка']['точность'] = 'всегда два'
    assert filming_problems([row], REGISTRY)


def test_shots_master_keeps_user_visibility_rule_not_action_heuristic():
    text = Path('templates/node_groups/plan_cinema/scenes_to_frames_plan_ru.md').read_text(encoding='utf-8')
    assert 'важное в начале уже не будет видно в середине/конце' in text
    assert 'персонажа нет в кадре в начале' in text
    assert 'в начале показано место, которое резко сменяется' in text
    assert 'Две нужны, если меняется предмет/дверь' not in text
    assert 'действие необратимо' not in text
    assert 'Для точного жеста старт до, конец после' not in text


def test_actual_shots_prompt_has_no_hidden_accompany_and_keeps_new_pair_rule():
    nodes_text = Path('app/services/plan_cinema/nodes.py').read_text(encoding='utf-8')
    assert 'accompany = (' not in nodes_text
    prompt = Path('templates/node_groups/plan_cinema/shots-prompt.md').read_text(encoding='utf-8')
    assert 'Пара «старт/конец» нужна только в двух случаях' in prompt
    assert 'Исчезновение персонажа или предмета из кадра само по себе пару не вызывает' in prompt
    assert 'открытие/закрытие' not in prompt


def test_pair_validation_error_points_to_missing_beginning_not_action_type():
    row = shot()
    row['съемка']['точность'] = 'старт/конец'
    row['съемка']['изменения'] = {}
    issues = filming_problems([row], REGISTRY)
    assert any('важное начало' in issue for issue in issues)
    assert all('необратимое' not in issue for issue in issues)
