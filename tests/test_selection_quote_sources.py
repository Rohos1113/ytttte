import pytest

from app.services.plan_cinema.node_frame_selection import (
    _validate_visual,
    selection_quote_sources,
    validate_selection,
)


def card():
    return {"действие": "Берёт полотенце", "съемка": {"задача": "Показать захват"}, "image_prompt": {
        "start": {"shot_data": {"позы": "Правая рука держит тарелку", "кто_где": "Перед мойкой", "эмоции": "Спокойно", "оптика_шота": "Камера справа"}},
        "end": {"shot_data": {"позы": "Левая рука держит полотенце", "оптика_шота": "Камера слева"}}}}


def choice(quote, moment="начало"):
    return {"тип": "кадр", "момент": moment, "причина": "Значимое состояние", "цитата": quote}


def test_exact_selected_pose_is_valid_quote_source():
    value = card()
    assert "Правая рука держит тарелку" in selection_quote_sources(value, "start")
    assert validate_selection(value, choice("Правая рука держит тарелку"))["source_phase"] == "start"


@pytest.mark.parametrize("quote", ["Левая рука держит полотенце", "Неизвестный человек у окна"])
def test_other_phase_or_invented_quote_is_refused(quote):
    with pytest.raises(ValueError, match="Цитата выбора"):
        validate_selection(card(), choice(quote))


def test_physical_quote_does_not_become_optical_anchor():
    state = card()["image_prompt"]["start"]
    state["visible_characters"] = []
    row = {"визуальная_постановка": "Крупно руки", "промт_картинки": "КАДР: Крупно руки", "опоры_постановки": ["Правая рука держит тарелку"]}
    with pytest.raises(ValueError, match="Опоры постановки"):
        _validate_visual(row, state)


@pytest.mark.parametrize("moment", ["начало", "конец"])
def test_source_pair_permission_does_not_force_model_to_choose_pair(moment):
    value = card()
    value["съемка"].update(точность="старт/конец", причина_пары="Важное начало исчезнет из вида")
    result = validate_selection(value, choice("Берёт полотенце", moment))
    assert result["kind"] == "frame"
    assert result["source_phase"] == ("start" if moment == "начало" else "end")


def test_model_pair_still_requires_source_permission_and_explanation():
    value = card()
    pair = {**choice("Берёт полотенце"), "тип": "старт/конец", "важное_начало": "Захват", "почему_не_видно_позже": "Закрывается"}
    with pytest.raises(ValueError, match="Пара без"):
        validate_selection(value, pair)
    value["съемка"].update(точность="старт/конец", причина_пары="Важное начало исчезнет из вида")
    assert validate_selection(value, pair)["kind"] == "pair"
    pair.pop("важное_начало")
    with pytest.raises(ValueError, match="Пара требует"):
        validate_selection(value, pair)
