from types import SimpleNamespace

import pytest

from app.services.plan_cinema import adaptive_vo, nodes, vo_shots


def project(tmp_path):
    return SimpleNamespace(id=42, data_dir=str(tmp_path), meta={})


@pytest.mark.asyncio
async def test_partition_halves_source_and_resumes_accepted_children(tmp_path, monkeypatch):
    text = 'Первое слово. Второе слово! Третье слово? Четвертое слово.'
    scenes = [{"номер": 1}, {"номер": 2}]
    calls = []
    fail_last = True

    async def ask(_project, _key, prompt, _accompany):
        nonlocal fail_last
        selected = prompt.split('SOURCE=')[1].split('\n\n')[0]
        calls.append(selected)
        if len(adaptive_vo.source_sentences(selected)) > 1:
            raise ValueError('bad JSON')
        if selected.startswith('Четвертое') and fail_last:
            raise OSError('provider unavailable')
        number = 1 if selected.startswith(('Первое', 'Второе')) else 2
        return {"сцены": [{"номер": number, "закадр": selected.lower()}]}

    monkeypatch.setattr(nodes, '_ask_json', ask)
    master = 'SCENES={{СЦЕНЫ}}\nSOURCE={{ЗАКАДР}}'
    with pytest.raises(RuntimeError, match='минимальная'):
        await adaptive_vo.partition(project(tmp_path), 'shots', scenes, text, master)
    before = list(calls)
    fail_last = False
    result = await adaptive_vo.partition(project(tmp_path), 'shots', scenes, text, master)
    assert calls[len(before):] == ['Четвертое слово.']
    assert vo_shots.scene_chunk_problems([1, 2], result, text) == []
    assert result[0]['закадр'] == 'Первое слово. Второе слово!'
    assert result[1]['закадр'] == 'Третье слово? Четвертое слово.'


@pytest.mark.asyncio
async def test_partition_rejects_skipped_scene_at_singleton(tmp_path, monkeypatch):
    async def ask(*args):
        return {'сцены': [{'номер': 3, 'закадр': 'Одна фраза.'}]}

    monkeypatch.setattr(nodes, '_ask_json', ask)
    with pytest.raises(RuntimeError, match='chronological'):
        await adaptive_vo.partition(project(tmp_path), 'shots', [{'номер': i} for i in (1, 2, 3)],
                                    'Одна фраза.', '{{ЗАКАДР}}')


@pytest.mark.asyncio
async def test_vo_shots_validation_halves_and_reindexes(tmp_path, monkeypatch):
    text = 'Первое предложение. Второе предложение! Третье предложение? Четвёртое предложение.'
    calls = []
    contexts = []

    async def plan(_project, _key, scene, speech, background, **kwargs):
        selected = kwargs['scene_vo']
        calls.append(selected)
        contexts.append(kwargs['_batch_mode'])
        if len(adaptive_vo.source_sentences(selected)) > 1:
            return nodes._ShotAttempt([{'закадр': 'Потерянный текст'}], [])
        return nodes._ShotAttempt([{'id': 'K1', 'порядок': 1, 'закадр': selected.lower(), 'действие': selected}], [])

    monkeypatch.setattr(nodes, '_plan_scene_shots', plan)
    monkeypatch.setattr(nodes, '_read_vo_prompt', lambda *args: 'master')
    job = {'scene': {'номер': 7, 'id': 'scene-id', 'сцена': 'Full scene context'},
           'scene_vo': text, 'speech': {'тип': 'нет', 'реплики': []}, 'background': {}}
    result = await adaptive_vo.scene_shots(project(tmp_path), 'shots', job, [])
    assert [len(adaptive_vo.source_sentences(call)) for call in calls] == [4, 2, 1, 1, 2, 1, 1]
    assert [row['id'] for row in result] == ['S7-K1', 'S7-K2', 'S7-K3', 'S7-K4']
    assert vo_shots.shots_partition_problems(text, result) == []
    assert all(contexts)
    assert result[-1]['закадр'] == 'Четвёртое предложение.'
    assert await adaptive_vo.scene_shots(project(tmp_path), 'shots', job, []) == result
    assert len(calls) == 7


@pytest.mark.asyncio
async def test_dialogue_boundary_rejects_replay_and_resumes(tmp_path, monkeypatch):
    replay = True
    calls = []

    async def plan(*args, **kwargs):
        selected = kwargs['scene_vo']
        calls.append(selected)
        if selected == 'Первая фраза. Вторая фраза.':
            raise OSError('provider')
        reference = 1 if selected.startswith('Первая') or replay else 2
        return nodes._ShotAttempt([{'закадр': selected, 'реплики_ids': [reference]}], [])

    monkeypatch.setattr(nodes, '_plan_scene_shots', plan)
    monkeypatch.setattr(nodes, '_read_vo_prompt', lambda *args: 'master')
    job = {'scene': {'номер': 2}, 'scene_vo': 'Первая фраза. Вторая фраза.',
           'background': {}, 'speech': {'реплики': [{'кто': 'c01', 'текст': 'Один'},
                                                    {'кто': 'c02', 'текст': 'Два'}]}}
    with pytest.raises(RuntimeError, match='repeated'):
        await adaptive_vo.scene_shots(project(tmp_path), 'shots', job, [])
    replay = False
    result = await adaptive_vo.scene_shots(project(tmp_path), 'shots', job, [])
    assert calls == ['Первая фраза. Вторая фраза.', 'Первая фраза.', 'Вторая фраза.', 'Вторая фраза.']
    assert [row['реплики_ids'] for row in result] == [[1], [2]]
    assert result[-1]['реплики'] == [{'кто': 'c02', 'текст': 'Два'}]


@pytest.mark.asyncio
async def test_control_exception_does_not_split(tmp_path, monkeypatch):
    class AuthError(Exception):
        context = {'status_code': 401}

    calls = []

    async def ask(*args):
        calls.append(1)
        raise AuthError('auth')

    monkeypatch.setattr(nodes, '_ask_json', ask)
    with pytest.raises(AuthError):
        await adaptive_vo.partition(project(tmp_path), 'shots', [{'номер': 1}],
                                    'Первая фраза. Вторая фраза.', '{{ЗАКАДР}}')
    assert calls == [1]


@pytest.mark.parametrize('bad', ['Один три.', 'Один два два.', 'Два один.'])
def test_exact_source_gate_rejects_loss_duplicates_reordering(bad):
    with pytest.raises(ValueError):
        adaptive_vo.exact_source_rows('Один два.', [{'закадр': bad}])


@pytest.mark.asyncio
async def test_run_vo_handler_orders_parallel_answers_and_validates_full_coverage(tmp_path, monkeypatch):
    chunks = [{'номер': 1, 'закадр': 'Первая сцена начинается здесь.'},
              {'номер': 2, 'закадр': 'Вторая сцена продолжает рассказ.'}]
    frames = [SimpleNamespace(uuid=f'scene-{i}', number=i, attrs={}) for i in (1, 2)]
    written = []
    artifacts = []

    async def load_scenes(*args):
        return frames

    async def empty(*args):
        return {}

    async def write_attrs(*args):
        written.append(args[-2])

    def save(*args):
        artifacts.append(args[-1])
        return tmp_path / 'shots.json'

    apply = SimpleNamespace(load_scenes=load_scenes, load_backgrounds=empty,
                            load_characters=empty, write_scene_attrs=write_attrs, save_artifact=save)
    monkeypatch.setattr(nodes, '_apply', lambda: apply)

    async def partition(*args):
        return chunks

    async def shots(_project, _key, job, _registry):
        return [{'id': 'K1', 'закадр': job['scene_vo']}]

    async def batches(jobs, ask, commit, **kwargs):
        for job in reversed(jobs):
            await commit(await ask(job))

    monkeypatch.setattr(nodes, '_vo_partition', partition)
    monkeypatch.setattr(adaptive_vo, 'scene_shots', shots)
    monkeypatch.setattr(nodes, '_run_in_batches', batches)
    session = SimpleNamespace(flush=empty, commit=empty)
    text = ' '.join(row['закадр'] for row in chunks)
    result = await nodes._run_shots_vo(session, project(tmp_path), node_key='shots',
                                      source=SimpleNamespace(text=text, node_key='script'))
    assert written == ['scene-2', 'scene-1']
    assert [op['frame_uuid'] for op in artifacts[-1]['ops']] == ['scene-1', 'scene-2']
    assert 'покрытие VO pass' in result.reply_text
    assert all(frame.voiceover_text and frame.duration_seconds > 0 for frame in frames)


def test_sentence_units_preserve_source_words_and_do_not_chop_long_sentence():
    text = 'Ёжик — «в тумане»!\n\nСледующая фраза без точки'
    units = adaptive_vo.source_sentences(text)
    assert len(units) == 2
    assert vo_shots.same_words(text, ' '.join(unit['text'] for unit in units))
    assert len(adaptive_vo.source_sentences(' '.join(['слово'] * 1000))) == 1
