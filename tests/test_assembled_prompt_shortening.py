"""Exercise the actual assembled runner, with model calls replaced offline."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import apply, locations_render, nodes
from app.services.plan_cinema import assembled_prompt_node as node
from app.services.plan_cinema.prompt_blocks import (
    BACKGROUND_LOCK,
    PREVIOUS_NOTE,
    START_NOTE,
    prompt_body,
    prompt_suffix,
)
from app.services.plan_cinema.prompt_shortening import verified_shortening
from tests.test_assembled_prompt_node import card_data


@pytest.mark.asyncio
async def test_actual_runner_rewrites_overlength_body_and_keeps_refs(monkeypatch, tmp_path):
    card = card_data(pair=True)
    card["image_prompt"]["end"] = copy.deepcopy(card["image_prompt"]["start"])
    card['предметы'] = ['p01']
    for phase in ("start", "end"):
        card['image_prompt'][phase]['shot_data']['задача'] = 'Повтор задачи. ' * 360
    frame = SimpleNamespace(id=1, uuid='scene', number=1, attrs={'кадры': [{'id': 'S1-K1'}]}, image_prompt='')
    monkeypatch.setattr(apply, 'load_scenes', AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, 'load_characters', AsyncMock(return_value={}))
    monkeypatch.setattr(apply, 'load_props', AsyncMock(return_value={}))
    monkeypatch.setattr(locations_render, 'load_locations', AsyncMock(return_value={}))
    monkeypatch.setattr(node, 'compile_cards', Mock(return_value=([], [card])))
    monkeypatch.setattr(node, 'location_reference', Mock(return_value={}))
    monkeypatch.setattr(node, 'source_fingerprint', Mock(return_value='same'))
    requests = []
    async def ask(_project, _key, request, _description):
        requests.append(request)
        payload = json.loads(request[request.index('\n') + 1:])
        if request.startswith('НЕЗАВИСИМАЯ'):
            return {'equivalent': True, 'requirements': [True] * len(payload['source']['required_text']), 'issues': []}
        body = payload['original_body']
        assert len(body) > 4900
        assert 'Рефы:' not in body and 'Без текста, сеток и панелей.' not in body
        assert 'Фон: детали фона' not in body
        assert 'как на референсе S1-K1 START' not in body
        assert 'Референс S1-K1 START прошлый кадр' not in body
        return {'body': body.replace('Повтор задачи. ' * 360, 'Повтор задачи.')}
    monkeypatch.setattr(nodes, '_ask_json', AsyncMock(side_effect=ask))
    write = AsyncMock()
    monkeypatch.setattr(apply, 'write_scene_attrs', write)
    artifact = Mock(return_value=tmp_path / 'report.json')
    monkeypatch.setattr(apply, 'save_artifact', artifact)
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    original = copy.deepcopy(card)
    result = await node.run_prompts(session, SimpleNamespace(id=6), node_key='n_excel_gpt_pk_prompts_v2')
    saved = write.call_args.args[3]['кадры'][0]
    contract = saved['image_prompt']
    assert card == original
    assert contract['source_mode'] == 'shots_direct_assembled_v1'
    assert contract['image_selection']['kind'] == 'pair'
    assert len(requests) == 4
    for phase, field in [('start', 'промт_картинки'), ('end', 'промт_картинки_конец')]:
        prompt = saved[field]
        assert len(prompt) <= 4900
        assert prompt == contract[phase]['prompt']
        assert prompt.count('РЕФЕРЕНСЫ') == 1
        assert prompt.endswith(prompt_suffix(contract[phase], saved))
        assert BACKGROUND_LOCK in prompt
        if phase == 'end':
            assert START_NOTE.format(name='S1-K1 START') in prompt
            assert PREVIOUS_NOTE.format(name='S1-K1 START') in prompt
        else:
            assert START_NOTE.format(name='S1-K1 START') not in prompt
            assert PREVIOUS_NOTE.format(name='S1-K1 START') not in prompt
        assert verified_shortening(contract, phase, contract[phase])
    assert 'вызовов модели 4' in result.reply_text
    assert artifact.call_args.args[3]['model_calls'] == 4
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_runner_commits_completed_scene_before_later_compile_failure(monkeypatch, tmp_path):
    frames = [SimpleNamespace(id=n, uuid=str(n), number=n, attrs={'кадры': [{'id': 'S1-K1'}]}, image_prompt='')
              for n in (1, 2)]
    monkeypatch.setattr(apply, 'load_scenes', AsyncMock(return_value=frames))
    monkeypatch.setattr(apply, 'load_characters', AsyncMock(return_value={}))
    monkeypatch.setattr(apply, 'load_props', AsyncMock(return_value={}))
    monkeypatch.setattr(locations_render, 'load_locations', AsyncMock(return_value={}))
    monkeypatch.setattr(node, 'compile_cards', Mock(side_effect=[([], [card_data()]), ValueError('second scene fails')]))
    monkeypatch.setattr(node, 'location_reference', Mock(return_value={}))
    monkeypatch.setattr(node, 'source_fingerprint', Mock(return_value='same'))
    write = AsyncMock()
    monkeypatch.setattr(apply, 'write_scene_attrs', write)
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    with pytest.raises(ValueError, match='second scene fails'):
        await node.run_prompts(session, SimpleNamespace(id=6), node_key='n_excel_gpt_pk_prompts_v2')
    session.commit.assert_awaited_once()
    assert write.call_args.args[2] == '1'


@pytest.mark.asyncio
async def test_assembled_header_must_match_exactly(monkeypatch):
    from app.services.plan_cinema.prompt_shortening import shorten_prompt
    card = card_data()
    state = card['image_prompt']['start']
    state['required_text'] = []
    body = 'ШОТ S1-K1 — НАЧАЛО. Один неподвижный кадр.\n' + 'Лишнее. ' * 650 + 'c01 у земли.'
    ask = AsyncMock(return_value={'body': 'ШОТ S1-K1 — КОНЕЦ. Один неподвижный кадр.\nc01 у земли.'})
    monkeypatch.setattr(nodes, '_ask_json', ask)
    with pytest.raises(ValueError, match='заголовок'):
        await shorten_prompt(None, 'n', body, state, card, assembled=True)
    assert ask.await_count == 3


async def test_assembled_identity_appearance_alias_keeps_source_and_rejects_extra(monkeypatch):
    from app.services.plan_cinema.prompt_shortening import shorten_prompt
    card = card_data()
    state = card['image_prompt']['start']
    state['visible_characters'][0]['code'] = 'c07'
    state['shot_data']['камера']['видимые'] = [{'код': 'c06'}]
    state['required_text'] = ['c06 на коленях.']
    body = 'ШОТ S1-K1 — ОДНА КАРТИНКА.\nc06 на коленях. ' + 'Повтор. ' * 700 + 'c07 — референс.'
    candidate = 'ШОТ S1-K1 — ОДНА КАРТИНКА.\nc06 на коленях. c07 — референс.'
    ask = AsyncMock(side_effect=[{'body': candidate}, {'equivalent': True, 'requirements': [True], 'issues': []}])
    monkeypatch.setattr(nodes, '_ask_json', ask)
    prompt, evidence = await shorten_prompt(None, 'n', body, state, card, assembled=True)
    assert prompt.startswith(candidate) and evidence['verified']
    assert state['visible_characters'][0]['code'] == 'c07'
    bad = AsyncMock(return_value={'body': candidate + ' c05 рядом.'})
    monkeypatch.setattr(nodes, '_ask_json', bad)
    with pytest.raises(ValueError, match='коды персонажей'):
        await shorten_prompt(None, 'n', body, state, card, assembled=True)


def test_resume_requires_matching_source_prompt_and_verified_semantics():
    from app.services.plan_cinema.prompt_shortening import POLICY, _digest, _source
    card = card_data()
    accepted = node.assemble_card(card, card)
    assert node._accepted_unchanged(accepted, card, 'n')
    accepted['image_prompt']['source_fingerprint'] = 'changed'
    assert not node._accepted_unchanged(accepted, card, 'n')
    accepted = node.assemble_card(card, card)
    state = accepted['image_prompt']['start']
    body = prompt_body(state['prompt'], state, accepted)
    assert body is not None
    state['required_text'] = [line for line in body.splitlines() if line.strip()]
    state['prompt'] = accepted['промт_картинки'] = 'Сокращённый проверенный промпт.\n' + prompt_suffix(state, accepted)
    accepted['image_prompt']['semantic_shortening'] = {'start': {
        'policy': POLICY, 'verified': True, 'source_sha256': _digest(_source(state)),
        'prompt_sha256': _digest(state['prompt'])}}
    assert node._accepted_unchanged(accepted, card, 'n')
    state['prompt'] = accepted['промт_картинки'] = 'Подмена.\n' + prompt_suffix(state, accepted)
    assert not node._accepted_unchanged(accepted, card, 'n')


async def test_runner_resume_skips_accepted_without_paid_calls(monkeypatch, tmp_path):
    card = card_data()
    saved = node.assemble_card(card, card)
    frame = SimpleNamespace(id=1, uuid='scene', number=1, attrs={'кадры': [saved]}, image_prompt=saved['промт_картинки'])
    monkeypatch.setattr(apply, 'load_scenes', AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, 'load_characters', AsyncMock(return_value={}))
    monkeypatch.setattr(apply, 'load_props', AsyncMock(return_value={}))
    monkeypatch.setattr(locations_render, 'load_locations', AsyncMock(return_value={}))
    monkeypatch.setattr(node, 'compile_cards', Mock(return_value=([], [card])))
    monkeypatch.setattr(apply, 'save_artifact', Mock(return_value=tmp_path / 'report.json'))
    ask, write = AsyncMock(), AsyncMock()
    monkeypatch.setattr(nodes, '_ask_json', ask)
    monkeypatch.setattr(apply, 'write_scene_attrs', write)
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
    await node.run_prompts(session, SimpleNamespace(id=6), node_key='n')
    ask.assert_not_awaited()
    write.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_runner_injects_previous_same_side_reference_notes(monkeypatch, tmp_path):
    def pair(shot_id, start_direction, end_direction):
        card = card_data(pair=True)
        card["id"] = shot_id
        card["image_prompt"]["end"] = copy.deepcopy(card["image_prompt"]["start"])
        for phase, direction in (("start", start_direction), ("end", end_direction)):
            state = card["image_prompt"][phase]
            state["shot_data"]["камера"]["направление"] = direction
            state["location"] = {"code": "loc_test", "layout": "two_views_9x16",
                                 "view_orientations": {"upper": "north", "lower": "south"}}
        return card

    cards = [
        pair("S1-K1", "На восток", "На восток"),
        pair("S1-K2", "На север", "На север"),
        pair("S1-K3", "На восток", "На восток"),
    ]
    frame = SimpleNamespace(
        id=1, uuid="scene", number=1,
        attrs={"кадры": [{"id": card["id"]} for card in cards]}, image_prompt="",
    )
    monkeypatch.setattr(apply, "load_scenes", AsyncMock(return_value=[frame]))
    monkeypatch.setattr(apply, "load_characters", AsyncMock(return_value={}))
    monkeypatch.setattr(apply, "load_props", AsyncMock(return_value={}))
    monkeypatch.setattr(locations_render, "load_locations", AsyncMock(return_value={}))
    monkeypatch.setattr(node, "compile_cards", Mock(return_value=([], cards)))
    monkeypatch.setattr(node, "location_reference", Mock(return_value={}))
    monkeypatch.setattr(node, "source_fingerprint", Mock(return_value="same"))
    write = AsyncMock()
    monkeypatch.setattr(apply, "write_scene_attrs", write)
    monkeypatch.setattr(apply, "save_artifact", Mock(return_value=tmp_path / "report.json"))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())

    await node.run_prompts(session, SimpleNamespace(id=6, data_dir=str(tmp_path)), node_key="n")

    saved = {card["id"]: card for card in write.call_args.args[3]["кадры"]}
    k1_start, k1_end = saved["S1-K1"]["image_prompt"]["start"], saved["S1-K1"]["image_prompt"]["end"]
    k2_start, k2_end = saved["S1-K2"]["image_prompt"]["start"], saved["S1-K2"]["image_prompt"]["end"]
    k3_start, k3_end = saved["S1-K3"]["image_prompt"]["start"], saved["S1-K3"]["image_prompt"]["end"]
    assert PREVIOUS_NOTE.format(name="S1-K1 START") in saved["S1-K1"]["промт_картинки_конец"]
    assert PREVIOUS_NOTE.format(name="S1-K2 START") in saved["S1-K2"]["промт_картинки_конец"]
    assert PREVIOUS_NOTE.format(name="S1-K1 END") in saved["S1-K3"]["промт_картинки"]
    assert "прошлый кадр S1-K1 END (прошлый кадр той же стороны)" in saved["S1-K3"]["промт_картинки"]
    assert START_NOTE.format(name="S1-K1 END") not in saved["S1-K3"]["промт_картинки"]
    assert PREVIOUS_NOTE.format(name="S1-K3 START") in saved["S1-K3"]["промт_картинки_конец"]
    assert k1_start.get("shot_data", {}).get("reference_chain") is None
    assert k2_start.get("shot_data", {}).get("reference_chain") is None
    assert k3_start["shot_data"]["reference_chain"]["previous"]["name"] == "S1-K1 END"
    assert k1_end["shot_data"]["reference_chain"]["start_fixed"] is True
    assert k2_end["shot_data"]["reference_chain"]["start_fixed"] is True
    assert k3_end["shot_data"]["reference_chain"]["start_fixed"] is True


@pytest.mark.asyncio
async def test_assembled_source_character_codes_in_names_and_previous_notes(monkeypatch):
    """Код невидимого персонажа в имени вариации/примечании исходника не блокирует сборку."""
    from app.services.plan_cinema.prompt_shortening import shorten_prompt
    card = card_data()
    state = card['image_prompt']['start']
    state['required_text'] = []
    state['visible_characters'] = [{'code': 'c31'}]
    body = (
        'ШОТ S1-K1 — НАЧАЛО. Один неподвижный кадр.\n'
        'ПЕРСОНАЖИ В КАДРЕ\nc31 — Лоргар (вариация c01)\n'
        'Положение: упоминание c02 в прошлом кадре. ' + 'Повтор. ' * 700
    )
    candidate = (
        'ШОТ S1-K1 — НАЧАЛО. Один неподвижный кадр.\n'
        'ПЕРСОНАЖИ В КАДРЕ\nc31 — Лоргар (вариация c01). упоминание c02.'
    )
    ask = AsyncMock(side_effect=[{'body': candidate}, {'equivalent': True, 'requirements': [True], 'issues': []}])
    monkeypatch.setattr(nodes, '_ask_json', ask)
    prompt, evidence = await shorten_prompt(None, 'n', body, state, card, assembled=True)
    assert prompt.startswith('ШОТ S1-K1 — НАЧАЛО') and evidence['verified']
    assert state['visible_characters'] == [{'code': 'c31'}]
