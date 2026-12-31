from app.services.plan_cinema.cast_identity import names_in_scene


def test_full_double_name_wins_over_embedded_victor():
    registry={
      'c01':{'имя':'Виктор, жилец квартиры'},
      'c03':{'имя':'Второй Виктор, двойник Виктора'},
    }
    assert names_in_scene('Второй Виктор повторяет движение Виктора.', registry)==['c03','c01']


def test_plain_victor_does_not_match_second_victor():
    registry={'c01':{'имя':'Виктор'},'c03':{'имя':'Второй Виктор'}}
    assert names_in_scene('Второй Виктор стоит у стены.', registry)==['c03']


async def test_explicit_codes_do_not_get_recomputed(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.services.plan_cinema import nodes

    frame=SimpleNamespace(uuid='test',attrs={'персонажи':['c01','c02'],
        'сцена':'Второй Виктор упомянут, но явный состав уже назначен.'})
    registry={'c01':{'имя':'Виктор'},'c02':{'имя':'Вика'},'c03':{'имя':'Второй Виктор'}}
    writer=AsyncMock()
    monkeypatch.setattr(nodes,'_apply',lambda:SimpleNamespace(
        load_characters=AsyncMock(return_value=registry),
        load_scenes=AsyncMock(return_value=[frame]),write_scene_attrs=writer))
    await nodes._map_scene_characters_to_codes(None,SimpleNamespace())
    await nodes._map_scene_characters_to_codes(None,SimpleNamespace())
    assert frame.attrs['персонажи']==['c01','c02']
    writer.assert_not_awaited()
