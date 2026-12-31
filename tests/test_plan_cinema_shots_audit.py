"""Проверка Шотов: надетые вещи, переходы, пары и движение камеры."""

from __future__ import annotations

from app.services.plan_cinema import shots_audit as audit


def _person(code: str = "c01", name: str = "Лоргар", **extra):
    return {"код": code, "имя": name, **extra}


def _item(code: str, name: str, state: str, *, owner=None, where: str = "на крюке"):
    return {
        "код": code,
        "название": name,
        "где": where,
        "у_кого": owner,
        "состояние": state,
        "виден": True,
    }


def _card(order: int, before_people, before_items, after_people, after_items, action: str):
    return {
        "id": f"S1-L{order}",
        "логика_порядок": order,
        "действие": action,
        "до": {"персонажи": before_people, "предметы": before_items},
        "после": {"персонажи": after_people, "предметы": after_items},
    }


def _shot(shot_id: str, logic: list[int], *, items=None, action: str = "действие", movement: str = "Удержание позиции: камера неподвижна."):
    return {
        "id": shot_id,
        "сцена": 1,
        "логика_ids": logic,
        "действие": action,
        "предметы": list(items or []),
        "пространство": {"initial": {}, "changes": []},
        "съемка": {
            "точность": "одна картинка",
            "задача": "показать действие",
            "начало": {
                "план": "общий",
                "ракурс": {"горизонтальный": "спереди", "вертикальный": "на уровне объекта", "показ": "прямой обзор"},
                "точка": "напротив",
                "высота": "уровень глаз",
                "направление": "на персонажа",
                "фокус": "персонаж",
                "видимые": [{"код": "c01", "часть_тела": "фигура", "место_в_изображении": "центр"}],
            },
            "движение": movement,
            "стык": {"следующий": None, "тип": "конец сцены", "причина": "конец"},
        },
    }


def _robe_scene():
    hanging = _item("p02", "рубище", "Висит на крюке; ещё не надета.")
    worn = _item("p02", "рубище", "Надето; ткань на теле.", owner="c04", where="на теле Лоргара")
    cards = [
        _card(1, [_person()], [hanging], [_person()], [hanging], "Лоргар смотрит на рубище."),
        _card(
            2,
            [_person()],
            [hanging],
            [_person("c04", "Лоргар — пепельная кожа и рубище (вариация c01)")],
            [worn],
            "Лоргар снимает рубище с крюка и облачается в него.",
        ),
        _card(
            3,
            [_person("c04", "Лоргар — пепельная кожа и рубище (вариация c01)")],
            [worn],
            [_person("c04", "Лоргар — пепельная кожа и рубище (вариация c01)")],
            [worn],
            "Лоргар стоит в рубище.",
        ),
    ]
    shots = [
        _shot("S1-K1", [1], items=["p02"]),
        _shot("S1-K2", [2], items=["p02"], action="Лоргар снимает рубище и облачается."),
        _shot("S1-K3", [3], items=["p02"], action="Лоргар стоит в рубище."),
    ]
    return shots, cards


def test_worn_item_is_removed_only_after_wearing():
    shots, cards = _robe_scene()
    repairs: list[dict] = []
    unresolved: list[dict] = []
    result = audit._repair_shots(shots, cards, repairs, unresolved)
    assert result[0]["предметы"] == ["p02"]
    assert result[1]["предметы"] == ["p02"]
    assert result[2]["предметы"] == []
    # На следующем старте появляется вариант внешности.
    assert any(
        change["field"] == "appearance" and change["to"] == "c04"
        for change in result[2]["пространство"]["changes"]
    )


def test_worn_item_removed_from_space_cards_after_wearing():
    _, cards = _robe_scene()
    new_cards, repairs = audit._repair_space_cards(cards)
    assert [item["код"] for item in new_cards[1]["до"]["предметы"]] == ["p02"]
    assert new_cards[1]["после"]["предметы"] == []
    assert new_cards[2]["до"]["предметы"] == []
    assert new_cards[2]["после"]["предметы"] == []
    assert repairs


def test_item_transition_is_added_to_next_start():
    blade_before = _item("p04", "клинок", "В правой руке Эреба.", where="в руке Эреба")
    blade_after = _item("p04", "клинок", "Лежит на подкладке.", where="на подкладке")
    cards = [
        _card(
            1,
            [_person()],
            [blade_before],
            [_person()],
            [blade_after],
            "Эреб кладёт клинок на подкладку.",
        ),
    ]
    shots = [
        _shot("S1-K1", [1], items=["p04"], action="Эреб кладёт клинок на подкладку."),
        _shot("S1-K2", [1], items=["p04"], action="Лидер смотрит на клинок."),
    ]
    repairs: list[dict] = []
    result = audit._repair_shots(shots, cards, repairs, [])
    changes = result[1]["пространство"]["changes"]
    assert any(change["entity"] == "p04" and change["field"] == "zone" for change in changes)


def test_significant_action_becomes_pair_and_empty_scene_gets_movement():
    cards = [
        _card(
            1,
            [_person()],
            [],
            [_person()],
            [],
            "Лоргар открывает дверь.",
        )
    ]
    shots = [
        _shot("S1-K1", [1], action="Лоргар открывает дверь."),
        _shot("S1-K2", [1], action="Лоргар входит в комнату."),
    ]
    # Разные стартовые камеры, чтобы у пары был читаемый END.
    shots[1]["съемка"]["начало"]["план"] = "средний до пояса"
    repairs: list[dict] = []
    result = audit._repair_shots(shots, cards, repairs, [])
    assert result[0]["съемка"]["точность"] == "старт/конец"
    assert result[0]["съемка"]["конец"]["план"] == "средний до пояса"
    assert any(change["поле"] == "съемка.точность" for change in repairs)
    assert not all(
        str(shot["съемка"].get("движение") or "").startswith("Удержание")
        for shot in result
    )


def test_variant_changes_are_removed_when_shot_uses_base_code():
    card = _card(
        1,
        [_person("c04", "Лоргар — пепельная кожа и рубище (вариация c01)")],
        [],
        [_person("c04", "Лоргар — пепельная кожа и рубище (вариация c01)")],
        [],
        "Лоргар садится.",
    )
    shot = _shot("S1-K1", [1], action="Лоргар садится.")
    shot["кто_где"] = "Лоргар (c01) — в кресле."
    shot["пространство"]["changes"] = [
        {"entity": "c04", "field": "pose", "from": "стоит", "to": "сидит", "action": "сел"},
        {"entity": "c01", "field": "pose", "from": "стоит", "to": "сидит", "action": "сел"},
    ]
    repairs: list[dict] = []
    audit._remove_variant_duplicates([shot], [card], repairs)
    assert [change["entity"] for change in shot["пространство"]["changes"]] == ["c01"]
    assert repairs


def test_continuous_transition_is_added_when_camera_already_moves():
    cards = [
        _card(1, [_person()], [], [_person()], [], "Лоргар идёт."),
        _card(2, [_person()], [], [_person()], [], "Лоргар продолжает идти."),
    ]
    shots = [
        _shot("S1-K1", [1], action="Лоргар идёт.", movement="Сопровождение: камера движется за Лоргаром."),
        _shot("S1-K2", [2], action="Лоргар продолжает идти.", movement="Сопровождение: камера движется за Лоргаром."),
        _shot("S1-K3", [2], action="Лоргар остановился.", movement="Удержание позиции: камера неподвижна."),
    ]
    for index, shot in enumerate(shots):
        shot["съемка"]["стык"]["следующий"] = shots[index + 1]["id"] if index + 1 < len(shots) else None
        shot["съемка"]["стык"]["тип"] = "склейка" if index + 1 < len(shots) else "конец сцены"
    repairs: list[dict] = []
    audit._ensure_continuous_transitions(shots, repairs)
    assert any(
        ((shot.get("съемка") or {}).get("стык") or {}).get("тип") == "непрерывный переход"
        for shot in shots[:-1]
    )
    assert repairs


def test_report_contains_summary_and_scene():
    class Project:
        id = 7
        title = "Тест"
        data_dir = "."

    payload = {
        "создан": "2026-12-18T00:00:00+00:00",
        "итоги_до": {"кадров": 1, "пар": 0, "статичных": 1, "движущихся": 0},
        "итоги_после": {"кадров": 1, "пар": 1, "статичных": 1, "движущихся": 0},
        "исправлений": 1,
        "нерешённых": 0,
        "исправления": [{"сцена": 1, "кадр": "S1-K1", "поле": "съемка.точность", "было": "одна картинка", "стало": "старт/конец"}],
        "нерешённое": [],
        "сцены": [
            {
                "номер": 1,
                "место": "двор",
                "кадры": [
                    {
                        "id": "S1-K1",
                        "логика_ids": [1],
                        "действие": "Лоргар открывает дверь.",
                        "предметы": [],
                        "пространство": {"initial": {}, "changes": []},
                        "съемка": {
                            "точность": "старт/конец",
                            "начало": {"план": "общий", "ракурс": {"горизонтальный": "спереди", "вертикальный": "на уровне объекта"}, "видимые": []},
                            "конец": {"план": "средний", "ракурс": {"горизонтальный": "спереди", "вертикальный": "на уровне объекта"}, "видимые": []},
                            "движение": "Наезд: камера приближается.",
                            "стык": {"следующий": None, "тип": "конец сцены", "причина": "конец"},
                        },
                    }
                ],
                "пространственные_кадры": [],
            }
        ],
    }
    from app.services.plan_cinema import shots_audit_report as report

    html = report.build_report(Project(), payload)
    assert "Проверка Шотов" in html
    assert "S1-K1" in html
    assert "старт/конец" in html
