"""User contract: positive cast only, location is an image reference, not prose."""
from __future__ import annotations

import pytest

from app.services.plan_cinema import direct_prompt_node as node


def test_node_master_does_not_require_removed_location_or_absence_blocks():
    assert "весь блок геометрии локации" not in node.DIRECT_MASTER
    assert "Не включай текстовое описание локации" in node.DIRECT_MASTER
    assert "Не перечисляй отсутствующих персонажей" in node.DIRECT_MASTER


@pytest.mark.parametrize("removed", [
    "КОНТЕКСТ ЛОКАЦИИ: кирпичная комната",
    "ИСКЛЮЧЕНИЕ ЛЮДЕЙ: мать вне кадра",
])
def test_positive_finalizer_rejects_reintroduced_removed_blocks(removed):
    state = {"required_text": ["КАМЕРА ШОТА"], "visible_characters": [],
             "shot_data": {"positive_frame_only": True}}
    with pytest.raises(ValueError, match="Удалённые"):
        node.finalize("КАМЕРА ШОТА\n" + removed, state, {}, "")
