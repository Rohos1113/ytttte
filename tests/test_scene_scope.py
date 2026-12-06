from types import SimpleNamespace

import pytest

from app.services.plan_cinema.scene_scope import select_scenes, selected_scene_numbers, validate_scene_numbers


@pytest.mark.parametrize('numbers', [[], [0], [True], [1, 1], ['1'], None])
def test_invalid_scope_rejected(numbers):
    with pytest.raises(ValueError):
        validate_scene_numbers(numbers)


def test_only_selected_actual_scene_and_node():
    project = SimpleNamespace(meta={'plan_cinema_scene_scope': {'node_key': 'n_images_2', 'scene_numbers': [1]}})
    frames = [SimpleNamespace(number=1), SimpleNamespace(number=2)]
    assert selected_scene_numbers(project, 'n_images_2') == [1]
    assert selected_scene_numbers(project, 'other') is None
    assert select_scenes(frames, [1]) == frames[:1]
    assert select_scenes(frames, None) == frames
    with pytest.raises(ValueError):
        select_scenes(frames, [3])
    with pytest.raises(ValueError):
        select_scenes(frames + frames[:1], [1])
