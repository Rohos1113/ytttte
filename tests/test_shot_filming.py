"""Per-shot filming keeps start/end choices independent and permits group CU."""
from __future__ import annotations

import copy

import pytest

from app.services.plan_cinema.shot_filming import filming_problems

REGISTRY = [
    {"id": "c01", "имя": "Отец"}, {"id": "c02", "имя": "Мать"},
    {"id": "c03", "имя": "Сын"}, {"id": "c06", "имя": "Сын, вариация c03"},
    {"id": "c04", "имя": "Работник"},
]


def endpoint(*codes):
    return {
        "план": "крупный", "ракурс": {"горизонтальный": "спереди", "вертикальный": "на уровне объекта", "показ": "прямой обзор"},
        "точка": "Между дверью и окном", "высота": "На уровне глаз", "направление": "К столу на север",
        "фокус": "Все три лица читаются; фон размыт",
        "видимые": [{"код": code, "часть_тела": "Лицо и плечи", "место_в_изображении": "В глубину по диагонали"} for code in codes],
    }


def shot(ident="S1-K1", following=None):
    return {
        "id": ident, "кто_где": "Отец (c01) у окна. Мать (c02) у стола. Сын (c03) у двери.",
        "позы": "Отец (c01) стоит. Мать (c02) стоит. Сын (c03) стоит.",
        "съемка": {
            "задача": "Показать общую реакцию родителей и сына", "начало": endpoint("c01", "c02", "c03"),
            "конец": endpoint("c01", "c02", "c03"), "движение": "Удержание позиции",
            "стык": {"следующий": following, "тип": "склейка" if following else "конец сцены", "причина": "Следующая реакция"},
        },
    }


def test_group_closeup_three_people_is_valid_and_inputs_unchanged():
    rows = [shot()]
    before = copy.deepcopy(rows)
    assert filming_problems(rows, REGISTRY) == []
    assert rows == before


def test_start_and_end_sizes_angles_focus_visibility_can_differ():
    row = shot()
    row["съемка"]["конец"] = endpoint("c03")
    row["съемка"]["конец"].update(план="общий", фокус="Сын и порог в резкости")
    row["съемка"]["конец"]["ракурс"].update(горизонтальный="со спины", вертикальный="снизу под углом")
    assert filming_problems([row], REGISTRY) == []


def test_empty_visible_list_allows_object_insert():
    row = shot()
    for state in ("начало", "конец"):
        row["съемка"][state] = endpoint()
        row["съемка"][state].update(план="деталь", фокус="Письмо")
        row["съемка"][state]["ракурс"].update(горизонтальный="не применяется", вертикальный="строго сверху")
    assert filming_problems([row], REGISTRY) == []


@pytest.mark.parametrize("value", ["сверху", "снизу", "на уровне глаз", "нижний, от земли"])
def test_string_rakurs_accepted(value):
    row = shot()
    row["съемка"]["точность"] = "одна картинка"
    row["съемка"].pop("конец")
    row["съемка"]["начало"]["ракурс"] = value
    assert filming_problems([row], REGISTRY, require_mode=True) == []


def test_unknown_string_rakurs_rejected():
    row = shot()
    row["съемка"]["точность"] = "одна картинка"
    row["съемка"].pop("конец")
    row["съемка"]["начало"]["ракурс"] = "сбоку"
    assert any(
        "S1-K1 съемка.начало.ракурс" in problem
        for problem in filming_problems([row], REGISTRY, require_mode=True)
    )


@pytest.mark.parametrize("mutate", [
    lambda r: r.pop("съемка"),
    lambda r: r["съемка"].pop("задача"),
    lambda r: r["съемка"].update(движение=""),
    lambda r: r["съемка"]["начало"].update(план="параллельный"),
    lambda r: r["съемка"]["конец"].update(план=[]),
    lambda r: r["съемка"]["начало"]["ракурс"].update(вертикальный="уровень потолка"),
    lambda r: r["съемка"]["начало"]["ракурс"].update(горизонтальный="немного сбоку"),
    lambda r: r["съемка"]["начало"]["ракурс"].update(показ="через голову"),
    lambda r: r["съемка"]["конец"].update(фокус=""),
    lambda r: r["съемка"]["конец"].update(видимые={}),
    lambda r: r["съемка"]["начало"]["видимые"][0].update(код="person1"),
    lambda r: r["съемка"]["начало"]["видимые"][0].update(часть_тела=""),
    lambda r: r["съемка"]["конец"]["видимые"].append({"код": "c01", "часть_тела": "Лицо", "место_в_изображении": "Справа"}),
    lambda r: r["съемка"]["стык"].update(тип="растворение"),
    lambda r: r["съемка"]["стык"].update(причина=""),
    lambda r: r["съемка"]["стык"].update(следующий="S1-K1"),
    lambda r: r["съемка"]["стык"].update(тип="склейка"),
])
def test_required_shape_and_closed_values_are_checked(mutate):
    row = shot()
    mutate(row)
    assert filming_problems([row], REGISTRY)


@pytest.mark.parametrize("code, expected", [("c04", "физически отсутствует"), ("c99", "нет в реестре")])
def test_unknown_or_physically_absent_cast_is_rejected(code, expected):
    row = shot()
    row["съемка"]["начало"]["видимые"] = endpoint(code)["видимые"]
    assert any(expected in p for p in filming_problems([row], REGISTRY))


@pytest.mark.parametrize("codes", [("person1",), ("c99",), ("c99", "c99"), ("c03", "c06")])
def test_character_code_validation_can_be_disabled(codes, monkeypatch):
    from app.services.plan_cinema import shot_filming

    row = shot()
    row["съемка"]["начало"] = endpoint(*codes)
    assert filming_problems([row], REGISTRY)

    def unexpected_presence_check(*args):
        pytest.fail("Disabled character checks must not inspect physical presence")

    monkeypatch.setattr(shot_filming, "present_codes", unexpected_presence_check)
    assert filming_problems([row], REGISTRY, validate_character_codes=False) == []


@pytest.mark.parametrize("mutate", [
    lambda r: r["съемка"]["начало"]["видимые"][0].update(код=123),
    lambda r: r["съемка"]["начало"]["видимые"][0].update(часть_тела=""),
    lambda r: r["съемка"]["начало"]["видимые"][0].pop("место_в_изображении"),
    lambda r: r["съемка"]["начало"].update(план="unknown"),
    lambda r: r["съемка"]["стык"].update(следующий="S1-K99"),
])
def test_disabling_character_codes_keeps_shape_fields_and_links_required(mutate):
    row = shot()
    row["съемка"]["начало"] = endpoint("person1")
    mutate(row)
    assert filming_problems([row], REGISTRY, validate_character_codes=False)


def test_variant_is_same_present_body_but_not_second_person():
    row = shot()
    row["съемка"]["начало"]["видимые"] = endpoint("c06")["видимые"]
    assert filming_problems([row], REGISTRY) == []
    row["съемка"]["начало"]["видимые"] = endpoint("c03", "c06")["видимые"]
    assert any("указан дважды" in p for p in filming_problems([row], REGISTRY))


def test_explicit_variant_reference_works_without_name_convention():
    registry = [*REGISTRY, {"id": "c07", "имя": "Другой вид", "variant_of": "c03"}]
    row = shot()
    row["съемка"]["начало"]["видимые"] = endpoint("c07")["видимые"]
    assert filming_problems([row], registry) == []


def test_immediate_links_and_only_final_scene_end():
    rows = [shot("S1-K1", "S1-K2"), shot("S1-K2")]
    assert filming_problems(rows, REGISTRY) == []
    rows[0]["съемка"]["стык"].update(следующий=None, тип="конец сцены")
    assert filming_problems(rows, REGISTRY)
    rows[0]["съемка"]["стык"].update(следующий="S1-K3", тип="склейка")
    assert filming_problems(rows, REGISTRY)


def test_no_registry_does_not_claim_presence_check_but_validates_syntax():
    row = shot()
    row["съемка"]["начало"]["видимые"] = endpoint("c99")["видимые"]
    assert filming_problems([row]) == []


@pytest.mark.parametrize("rows", [None, "shots", [], [None], [{"id": []}]])
def test_malformed_top_level_is_reported_not_crashed(rows):
    assert filming_problems(rows, REGISTRY)


def test_duplicate_source_ids_are_rejected():
    assert filming_problems([shot(), shot()], REGISTRY)


def test_ambiguous_unknown_or_cyclic_registry_variants_rejected():
    row = shot()
    assert filming_problems([row], [*REGISTRY, {"id": "c07", "base": "c99"}])
    assert filming_problems([row], [*REGISTRY, {"id": "c07", "base": "c03", "variant_of": "c02"}])
    assert filming_problems([row], [*REGISTRY, {"id": "c07", "base": "c08"}, {"id": "c08", "base": "c07"}])


def test_end_accepts_entry_present_at_immediate_next_start_but_start_does_not():
    rows = [shot("S1-K1", "S1-K2"), shot("S1-K2")]
    rows[1]["кто_где"] += " Работник (c04) у двери."
    rows[1]["позы"] += " Работник (c04) стоит."
    rows[0]["съемка"]["конец"] = endpoint("c04")
    assert filming_problems(rows, REGISTRY) == []
    rows[0]["съемка"]["начало"] = endpoint("c04")
    errors = filming_problems(rows, REGISTRY)
    assert any("начало" in error and "физически отсутствует" in error for error in errors)
    assert not any("конец" in error and "физически отсутствует" in error for error in errors)


def test_end_cannot_borrow_cast_from_beyond_immediate_next_start():
    rows = [shot("S1-K1", "S1-K2"), shot("S1-K2", "S1-K3"), shot("S1-K3")]
    rows[2]["кто_где"] += " Работник (c04) у двери."
    rows[2]["позы"] += " Работник (c04) стоит."
    rows[0]["съемка"]["конец"] = endpoint("c04")
    assert any("S1-K1 съемка.конец" in error and "физически отсутствует" in error for error in filming_problems(rows, REGISTRY))


def test_last_end_cannot_invent_entry_without_next_state():
    row = shot()
    row["съемка"]["конец"] = endpoint("c04")
    assert any("конец" in error and "физически отсутствует" in error for error in filming_problems([row], REGISTRY))


def test_end_can_keep_exiting_person_present_at_current_start():
    rows = [shot("S1-K1", "S1-K2"), shot("S1-K2")]
    rows[0]["кто_где"] += " Работник (c04) у двери."
    rows[0]["позы"] += " Работник (c04) стоит."
    rows[0]["съемка"]["конец"] = endpoint("c04")
    assert filming_problems(rows, REGISTRY) == []


def test_panel_field_is_allowed_and_checked():
    row = shot()
    row["съемка"]["начало"]["панель_локации"] = "верхнее"
    row["съемка"]["конец"]["панель_локации"] = "нижнее"
    assert filming_problems([row], REGISTRY) == []
    row["съемка"]["конец"]["панель_локации"] = "левое"
    assert any("панель_локации" in problem for problem in filming_problems([row], REGISTRY))


def test_unknown_endpoint_field_is_still_rejected():
    row = shot()
    row["съемка"]["начало"]["лишнее"] = "поле"
    assert any("неверные поля endpoint" in problem for problem in filming_problems([row], REGISTRY))
