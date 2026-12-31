"""Offline regressions for accepted legacy batch progress."""
import json

import pytest

from app.services import apply_ops_batches as batches


def saved(tmp_path):
    return json.loads(next((tmp_path / 'node-progress').glob('*.json')).read_text())


@pytest.mark.asyncio
@pytest.mark.parametrize('kadry', [False, True])
async def test_failed_apply_does_not_advance_or_finish(tmp_path, monkeypatch, kadry):
    async def operator(**kw):
        return batches.OperatorApiResult(reply_text='', output_paths=[], apply_ops={
            'ops': [{'frame_uuid': 'a', 'fields': {'meaning': 'x'}}]})

    async def fail(payload):
        assert saved(tmp_path)['done'] == 0
        raise ValueError('database rejected apply')

    async def no_sleep(*args):
        pass

    messages = []

    async def callback(msg):
        messages.append(msg)

    monkeypatch.setattr(batches, 'run_operator_api', operator)
    monkeypatch.setattr(batches.asyncio, 'sleep', no_sleep)
    kw = dict(project_dir=tmp_path, node_key='legacy', role='test', output_mode='project_file',
              prompt='', accompanying='', db_ctx={'frames': [{'uuid': 'a', 'voiceover_text': 'A'}]},
              ctx_path=tmp_path / 'db_frames.json', project_id=1, dense=False,
              apply_fn=fail, kadry=kadry, on_progress=callback)
    if kadry:
        await batches.run_apply_ops_batched(**kw)  # legacy engine records a skipped pack
    else:
        with pytest.raises(ValueError, match='database rejected'):
            await batches.run_apply_ops_batched(**kw)
    assert saved(tmp_path)['done'] == 0
    assert saved(tmp_path)['complete'] is False
    assert not any(m.startswith('кадры ') for m in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize('kadry', [False, True])
async def test_recursive_split_and_duplicate_ops_count_unique_frames(tmp_path, monkeypatch, kadry):
    frames = [{'uuid': str(i), 'voiceover_text': str(i)} for i in range(12)]
    calls = []
    observed = []

    async def operator(**kw):
        chunk = json.loads(kw['input_paths'][0].read_text())['frames']
        calls.append(len(chunk))
        if len(chunk) > 6:
            raise ValueError('force recursive split')
        ops = [{'frame_uuid': fr['uuid'], 'fields': {'meaning': 'x'}} for fr in chunk]
        return batches.OperatorApiResult(reply_text='', output_paths=[], apply_ops={'ops': ops + ops})

    async def apply(payload):
        observed.append(saved(tmp_path)['done'])

    async def callback(msg):
        if msg.startswith('кадры '):
            observed.append(saved(tmp_path)['done'])

    monkeypatch.setattr(batches, 'run_operator_api', operator)
    monkeypatch.setattr(batches, 'frames_per_batch', lambda **kw: 12)
    await batches.run_apply_ops_batched(
        project_dir=tmp_path, node_key='legacy', role='test', output_mode='project_file',
        prompt='', accompanying='', db_ctx={'frames': frames}, ctx_path=tmp_path / 'db_frames.json',
        project_id=1, dense=False, apply_fn=apply, kadry=kadry, on_progress=callback)
    assert calls == [12, 6, 6]
    assert sorted(observed) == observed
    assert 0.5 in observed
    assert saved(tmp_path)['done'] == 1
    assert saved(tmp_path)['total'] == 1
    assert saved(tmp_path)['progress'] == 100
    assert saved(tmp_path)['complete'] is True


@pytest.mark.asyncio
async def test_fixed_initial_total_and_no_apply_stays_incomplete(tmp_path, monkeypatch):
    async def operator(**kw):
        return batches.OperatorApiResult(reply_text='', output_paths=[], apply_ops={
            'ops': [{'frame_uuid': 'a', 'fields': {'meaning': 'x'}}]})

    monkeypatch.setattr(batches, 'run_operator_api', operator)
    await batches.run_apply_ops_batched(
        project_dir=tmp_path, node_key='legacy', role='test', output_mode='project_file',
        prompt='', accompanying='', db_ctx={'frames': [{'uuid': 'a', 'voiceover_text': 'A'}]},
        ctx_path=tmp_path / 'db_frames.json', project_id=1, dense=False, kadry=False)
    assert saved(tmp_path)['done'] == 0
    assert saved(tmp_path)['complete'] is False
