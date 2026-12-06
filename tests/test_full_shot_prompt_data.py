"""Full physical and emotional Shots data must reach each image prompt."""
from app.services.plan_cinema.direct_shot_prompts import build_card
from tests.test_direct_shot_prompts import data
from tests.test_plan_cinema_prompts_v2 import TEMPLATE


def test_complete_staging_pose_emotion_and_shot_task_are_not_discarded():
    card, attrs, chars, location = data()
    card['кто_где'] = 'Аделфус (c03) — у стола. Спереди — свободный проход на два шага; сзади — стена в 0,7 м; слева — стул; справа — дверь.'
    card['позы'] = 'Аделфус (c03) — сидит лицом на запад, правая ладонь раскрыта на колене, левая рука на спинке стула.'
    card['эмоции'] = 'Озабочен, ждёт решения; брови сведены.'
    card['съемка']['задача'] = 'Показать ожидание решения, а не произнесение реплики.'
    value = build_card(card, attrs, chars, location, TEMPLATE)['image_prompt_v2']
    assert value['status'] == 'ready', value['reasons']
    start = value['start']
    assert card['кто_где'] in start['prompt']
    assert card['позы'] in start['prompt']
    assert card['эмоции'] in start['prompt']
    assert card['съемка']['задача'] in start['prompt']
    assert start['shot_data']['кто_где'] == card['кто_где']
    assert start['shot_data']['позы'] == card['позы']
    assert start['shot_data']['эмоции'] == card['эмоции']
    assert start['shot_data']['камера'] == card['съемка']['начало']
    assert card['эмоции'] not in value['end']['prompt']
    assert 'у стола' not in value['end']['shot_data']['кто_где']


def test_known_complete_location_selects_upper_and_preserves_compass_mapping():
    card, attrs, chars, location = data()
    location['sha256'] = 'b5f9a378074719042daae0c8326437d2c914f9dd3af5455a8c2d850247555112'
    card['съемка']['начало']['направление'] = 'На север: южный край стола перед камерой, северная перегородка в глубине.'
    value = build_card(card, attrs, chars, location, TEMPLATE)['image_prompt_v2']
    assert value['status'] == 'ready', value['reasons']
    text = value['start']['shot_data']['ориентация_локации']
    assert 'Ориентир — верхнее изображение.' in text
    assert 'На верхнем изображении взгляд направлен на север: запад слева, восток справа, север в глубине, юг ближе к зрителю.' in text
    assert 'На нижнем изображении взгляд направлен на юг: восток слева, запад справа, юг в глубине, север ближе к зрителю.' in text
    assert 'Камера этого кадра смотрит на север: запад слева, восток справа, север в глубине, юг ближе к камере.' in text
    assert 'Оси:' not in text and 'N/W/E' not in text
    assert text in value['start']['prompt']
    assert text in value['start']['required_text']


def test_another_person_free_hands_do_not_hide_this_person_state():
    card, attrs, chars, location = data()
    card['кто_где'] = 'Другой персонаж (c12) — у окна, руки свободны.\n\nАделфус (c03) — у стола.'
    card['позы'] = 'Аделфус (c03) — сидит лицом на запад.'
    value = build_card(card, attrs, chars, location, TEMPLATE)['image_prompt_v2']
    assert value['status'] == 'ready', value['reasons']
    assert any('c03' in fact and 'держит: ничего' in fact for fact in value['start']['required_text'])
    for person in value['start']['visible_characters']:
        assert f"{person['code']}: экран {person['position']}; видно {person['visibility']}" in value['start']['required_text']
