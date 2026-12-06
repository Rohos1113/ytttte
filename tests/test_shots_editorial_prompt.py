"""Editorial freedom belongs to Shots without weakening source/world contracts."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_shots_editorial_tasks_preserve_existing_apply_ops_contract():
    prompt = (ROOT / 'templates/node_groups/plan_cinema/scenes_to_frames_plan_ru.md').read_text(encoding='utf-8')
    for word in ('диалог', 'реакци', 'перебив', 'последств', 'слуша', 'паспорт_локации', 'реплики_ids'):
        assert word in prompt.lower()
    assert 'РОВНО ОДИН финальный' in prompt
    assert 'КОРПУСА' in prompt
    assert 'не генерируй и не переписывай текст речи' in prompt.lower()
    fields = set(re.findall(r'^- `([^`]+)`:', prompt, flags=re.MULTILINE))
    assert {'действие', 'кто_где', 'позы', 'пространство', 'реплики_ids', 'логика_ids', 'съемка'} <= fields
    # Filming belongs to Shots, but lives inside its explicit nested contract,
    # not in legacy top-level fields or model-generated dialogue.
    assert not fields & {'camera', 'камера', 'ракурс', 'линза', 'говорит', 'реплика'}
    assert 'camera-sequence-v1' not in prompt
    assert 'один ведущий видимый акцент на шот' not in prompt.lower()
    assert 'целую исходную реплику можно один раз назначить шоту слушающего' in prompt
    assert 'Текущий СТАРТ наследует достигнутый КОНЕЦ предыдущего действия' in prompt
    assert 'Исключение — мотивированная статичная реакция' in prompt
    for quota in ('минимум две крупности', 'не больше одного на сцену', 'для 5–8'):
        assert quota not in prompt
    assert 'не задавай здесь объектив, ракурс, высоту' not in prompt
    assert 'Ты, нода Шотов, сразу выбираешь' in prompt
    assert 'Все исходные номера должны встретиться в исходном порядке без пропусков' in prompt
    assert 'Каждая исходная реплика встречается ровно один раз' in prompt


def test_shots_prompt_requires_complete_filming_with_independent_endpoints():
    prompt = (ROOT / 'templates/node_groups/plan_cinema/scenes_to_frames_plan_ru.md').read_text(encoding='utf-8')
    examples = re.findall(r'`(\{"задача":.*?\})`', prompt)
    assert len(examples) == 1
    filming = json.loads(examples[0])
    assert set(filming) == {'задача', 'начало', 'конец', 'движение', 'стык'}
    for phase in ('начало', 'конец'):
        endpoint = filming[phase]
        assert set(endpoint) == {'план', 'ракурс', 'точка', 'высота', 'направление', 'фокус', 'видимые'}
        assert set(endpoint['ракурс']) == {'горизонтальный', 'вертикальный', 'показ'}
        assert isinstance(endpoint['фокус'], str)
        assert isinstance(endpoint['видимые'], list)
        for visible in endpoint['видимые']:
            assert set(visible) == {'код', 'часть_тела', 'место_в_изображении'}
    assert set(filming['стык']) == {'следующий', 'тип', 'причина'}
    for requirement in ('не копируй начало в конец автоматически',
                        'человек вне рамки остаётся в мире',
                        'не получает visible=false из-за крупности/перебивки',
                        'Локация — постоянное пространственное мерило',
                        'null только у последнего'):
        assert requirement in prompt
