import copy
import json

import pytest

from app.services.plan_cinema.dialogue_semantics import validate_dialogue_semantics


@pytest.mark.asyncio
@pytest.mark.parametrize(("review", "accepted"), [
    ({"ok": True, "problems": []}, True),
    ({"ok": False, "problems": ["Неверный говорящий"]}, False),
    ({"ok": False, "problems": []}, False),
    ({"ok": True, "problems": ["Пропущен ответ"]}, False),
    ({"ok": "true", "problems": []}, False),
    ({"ok": 1, "problems": []}, False),
    ({"ok": True}, False),
    ({"ok": True, "problems": [], "extra": 1}, False),
    ({"ok": True, "problems": ""}, False),
    ({"ok": False, "problems": [1]}, False),
    ({"ok": False, "problems": [" "]}, False),
    ([], False), (None, False), ('{"ok":true,"problems":[]}', False),
])
async def test_review_schema_fail_closed(review, accepted):
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return review

    problems = await validate_dialogue_semantics({}, {}, [], "", ask)
    assert (not problems) is accepted
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_prompt_uses_current_candidate_not_stale_scene_products():
    scene = {
        "номер": 2, "сцена": "Сын отвечает отцу.", "место": "дом, день",
        "речь": {"stale": "OLD_SPEECH_TOKEN"},
        "кадры": [{"stale": "OLD_SHOT_TOKEN"}],
        "персонажи_из_сцен": "OLD_CAST_TOKEN", "неизвестное": "OLD_MISC_TOKEN",
    }
    speech = {"тип": "диалог", "реплики": [{"кто": "c06", "текст": "Нет, отец."}]}
    registry = [{"id": "c06", "имя": "Сын", "вариация": "c03"}]
    before = copy.deepcopy((scene, speech, registry))

    async def ask(prompt):
        for stale in ("OLD_SPEECH_TOKEN", "OLD_SHOT_TOKEN", "OLD_CAST_TOKEN", "OLD_MISC_TOKEN"):
            assert stale not in prompt
        payload = json.loads(prompt.split("МАТЕРИАЛЫ:\n", 1)[1])
        assert payload["текущая_сцена"] == {
            "номер": 2, "место": "дом, день", "сцена": "Сын отвечает отцу.",
        }
        assert payload["проверяемая_речь"] == speech
        assert payload["реестр_персонажей"] == registry
        assert payload["исходный_план"] == "PLAN_CONTEXT"
        for requirement in ("речевые акты", "каноническую идентичность", "хронология", "будущих", "опечаток"):
            assert requirement in prompt
        return {"ok": False, "problems": ["  Пропущен вопрос отца.  "]}

    assert await validate_dialogue_semantics(scene, speech, registry, "PLAN_CONTEXT", ask) == [
        "Пропущен вопрос отца.",
    ]
    assert (scene, speech, registry) == before


@pytest.mark.asyncio
async def test_transport_failure_does_not_accept():
    async def ask(prompt):
        raise RuntimeError("critic unavailable")

    with pytest.raises(RuntimeError, match="critic unavailable"):
        await validate_dialogue_semantics({}, {}, [], "", ask)
