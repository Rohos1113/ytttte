"""Only actual, explicitly declared endpoint changes are allowed."""
import pytest

from app.services.plan_cinema.shot_filming import filming_problems
from tests.test_filming_endpoint_identity import pair
from tests.test_shot_filming import REGISTRY


@pytest.mark.parametrize("changes", [None, [], {"камера": "Нет"}, {"фокус": ""}, {"фокус": "без изменения"}])
def test_invalid_or_fictitious_declared_change_is_rejected(changes):
    rows = pair()
    rows[0]["съемка"]["изменения"] = changes
    assert filming_problems(rows, REGISTRY)


def test_rack_focus_at_fixed_camera_is_allowed_only_as_explicit_change():
    rows = pair()
    rows[0]["съемка"]["конец"]["фокус"] = "Письмо резкое, лица мягкие"
    rows[0]["съемка"]["изменения"] = {"фокус": "Перевод резкости с лиц на письмо после вопроса"}
    assert filming_problems(rows, REGISTRY) == []
