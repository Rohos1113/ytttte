from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.plan_cinema import background_reference, location_card_actions, locations_render


def test_partial_reference_uses_original_contract_not_new_views(monkeypatch):
    old = {'source_key': 'original-source', 'виды': [{'id': 'old-v01'}]}
    attrs = {'id': 'f18', 'location_code': 'f18', 'location_reference_code': 'f16',
             'location_reference_attrs': old, 'source_key': 'new-source', 'виды': [{'id': 'new-v01'}]}
    spec = Mock(side_effect=lambda project, value: value)
    monkeypatch.setattr(location_card_actions, 'apply_card_overlay', lambda project, values: values)
    monkeypatch.setattr(locations_render, 'location_spec', spec)
    result = background_reference._location_card_spec(SimpleNamespace(), attrs)
    assert result['source_key'] == 'original-source'
    assert result['location_code'] == result['id'] == 'f16'
    assert result['виды'] == old['виды']
    assert attrs['source_key'] == 'new-source'


def test_partial_reference_requires_original_contract():
    with pytest.raises(ValueError, match='исходного контракта'):
        background_reference._location_card_spec(SimpleNamespace(), {'location_reference_code': 'f16'})
