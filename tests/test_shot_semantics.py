import copy
import json
from pathlib import Path

import pytest

from app.services.plan_cinema.shot_semantics import validate_shot_semantics


@pytest.mark.asyncio
@pytest.mark.parametrize(("review", "accepted"), [
    ({"ok": True, "problems": []}, True),
    ({"ok": False, "problems": ["S1-K2: потерян предмет"]}, False),
    ({"ok": False, "problems": []}, False),
    ({"ok": True, "problems": ["Ошибка"]}, False),
    ({"ok": "true", "problems": []}, False),
    ({"ok": 1, "problems": []}, False),
    ({"ok": True}, False),
    ({"ok": True, "problems": [], "extra": True}, False),
    ({"ok": False, "problems": [None]}, False),
    ({"ok": False, "problems": [""]}, False),
    ({"ok": False, "problems": ["  "]}, False),
    ({"ok": False, "problems": "wrong"}, False),
    (None, False), ([], False), ('{"ok":true,"problems":[]}', False),
])
async def test_strict_critic_schema(review, accepted):
    calls = []

    async def ask(prompt):
        calls.append(prompt)
        return review

    result = await validate_shot_semantics({}, [], {}, [], ask)
    assert (not result) is accepted
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_review_receives_only_current_products_and_identity_context():
    scene = {
        "номер": 1, "сцена": "Герой берёт вещь.", "место": "дом, день",
        "речь": "STALE_SPEECH", "кадры": "STALE_SHOTS",
        "персонажи_из_сцен": "STALE_CAST", "other": "STALE_OTHER",
    }
    shots = [{"id": "S1-K1", "позы": "Одна поза"}]
    speech = {"реплики": [{"кто": "c01", "текст": "Дай."}]}
    registry = [{"id": "c02", "вариация": "c01", "имя": "Герой"}]
    before = copy.deepcopy((scene, shots, speech, registry))

    async def ask(prompt):
        assert "STALE_" not in prompt
        data = json.loads(prompt.split("МАТЕРИАЛЫ:\n", 1)[1])
        assert data["проверяемые_шоты"] == shots
        assert data["исходная_речь"] == speech
        assert data["реестр_персонажей"] == registry
        assert data["исходная_сцена"] == {
            "номер": 1, "место": "дом, день", "сцена": "Герой берёт вещь.",
        }
        for requirement in (
            "каноническая идентичность", "ровно один раз", "ОДНО", "180°",
            "конкретная позиция камеры", "несколько значимых смен состояния",
            "Нет потолка", "без пропусков",
        ):
            assert requirement in prompt
        return {"ok": False, "problems": ["  S1-K1: неверная роль.  "]}

    assert await validate_shot_semantics(scene, shots, speech, registry, ask) == [
        "S1-K1: неверная роль.",
    ]
    assert (scene, shots, speech, registry) == before


@pytest.mark.asyncio
async def test_transport_failure_propagates():
    async def ask(prompt):
        raise RuntimeError("unavailable")

    with pytest.raises(RuntimeError, match="unavailable"):
        await validate_shot_semantics({}, [], {}, [], ask)


@pytest.mark.asyncio
async def test_no_artificial_six_shot_ceiling():
    shots = [{"id": f"S1-K{i}"} for i in range(1, 10)]

    async def ask(prompt):
        assert len(json.loads(prompt.split("МАТЕРИАЛЫ:\n", 1)[1])["проверяемые_шоты"]) == 9
        return {"ok": True, "problems": []}

    assert await validate_shot_semantics({}, shots, {}, [], ask) == []


def test_generation_prompt_has_registry_and_no_legacy_limit():
    root = Path(__file__).resolve().parents[1]
    prompt = (root / "templates/node_groups/plan_cinema/scenes_to_frames_plan_ru.md").read_text(encoding="utf-8")
    assert "{{РЕЕСТР}}" in prompt
    assert "от 2 до 6" not in prompt
    assert "120–400" not in prompt
    assert "нет минимального, целевого или максимального числа" in prompt
    assert "ОДНО выбранное мгновение" in prompt
    assert "180°" in prompt
    assert "Каждая исходная реплика встречается ровно один раз" in prompt
    assert "Не генерируй и не переписывай текст речи" in prompt
    assert "по `реплики_ids`" in prompt


@pytest.mark.parametrize(("expected", "actual", "valid"), [
    ([("c01", "Да"), ("c02", "Да")], [("c02", "Да"), ("c01", "Да")], False),
    ([("c01", "А"), ("c01", "Б")], [("c01", "Б"), ("c01", "А")], False),
    ([("c01", "Да"), ("c01", "Да")], [("c01", "Да"), ("c01", "Да")], True),
    ([("c01", "Да")], [("c01", "Да"), ("c01", "Да")], False),
    ([("c01", "Да"), ("c01", "Да")], [("c01", "Да")], False),
    ([], [("c01", "Выдумка")], False),
    ([("c03", "Да")], [("c06", "Да")], False),
    ([("c01", "Да")], [("c01", "да")], False),
    ([("c01", "«Да»")], [("c01", "Да")], False),
    ([("c01", "Да")], [("c01", " Да")], False),
    ([("c01", "Да")], [("", "Да")], False),
    ([], [("c01", "")], False),
    ([], [("", "")], True),
    ([("c01", str(i)) for i in range(9)], [("c01", str(i)) for i in range(9)], True),
])
def test_exact_replica_order_speaker_and_multiplicity(expected, actual, valid):
    from app.services.plan_cinema.shot_semantics import shot_replica_problems

    speech = {"реплики": [{"кто": who, "текст": text} for who, text in expected]}
    shots = [{"id": f"S1-K{i}", "говорит": who, "реплика": text} for i, (who, text) in enumerate(actual, 1)]
    assert (not shot_replica_problems(shots, speech)) is valid


@pytest.mark.parametrize("shots", [[None], [{"говорит": None, "реплика": ""}], [{"говорит": "c01", "реплика": 1}]])
def test_exact_rejects_malformed_shots(shots):
    from app.services.plan_cinema.shot_semantics import shot_replica_problems

    assert shot_replica_problems(shots, {"реплики": []})


@pytest.mark.parametrize("replies", [None, "bad", [None], [{"кто": "c01", "текст": ""}]])
def test_exact_rejects_malformed_source(replies):
    from app.services.plan_cinema.shot_semantics import shot_replica_problems

    assert shot_replica_problems([], {"реплики": replies})
