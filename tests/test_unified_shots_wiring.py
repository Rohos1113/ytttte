"""Unified Shots must never silently lose filming, even under prompt overrides."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import nodes


@pytest.mark.asyncio
async def test_shots_override_cannot_disable_required_filming(monkeypatch):
    monkeypatch.setattr(nodes, '_read_master', lambda *args: 'СЦЕНА={{СЦЕНА}} РЕЧЬ={{РЕЧЬ}}')
    monkeypatch.setattr(nodes, '_ask_json', AsyncMock(return_value={'ops': [{'fields': {'кадры': [
        {'id': 'S1-K1', 'действие': 'Слушает.', 'кто_где': 'c01 у стола',
         'позы': 'Стоит.', 'реплики_ids': [], 'пространство': {'changes': []}}
    ]}}]}))
    result = await nodes._plan_scene_shots(
        SimpleNamespace(id=4), 'shots', {'id': 's', 'номер': 1, 'место': 'Дом'},
        {'реплики': []}, None, registry=[], logic={'таймлайн': []},
    )
    assert any('съемка' in issue for issue in result.problems)


def test_camera_node_is_code_only():
    assert nodes._BY_KIND['camera'].uses_model is False
