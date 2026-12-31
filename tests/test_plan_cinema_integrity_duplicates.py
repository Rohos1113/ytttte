from app.services.plan_cinema.integrity_full_repair import (
    _clean_item_refs,
    duplicate_item_codes,
)


def test_duplicate_item_codes_only_from_duplicate_problems():
    report = {
        "проблемы": [
            {
                "нода_владелец": "Предметы",
                "что_не_так": "Записи дублируют элементы паспорта локации.",
                "доказательство": "p02 и p42 уже есть в паспорте.",
            },
            {
                "нода_владелец": "Предметы",
                "что_не_так": "Предмет отсутствует в реестре.",
                "доказательство": "p99 используется в сцене.",
            },
            {
                "нода_владелец": "Логика",
                "что_не_так": "Дублируется действие.",
                "доказательство": "p77.",
            },
        ]
    }
    assert duplicate_item_codes(report) == ["p02", "p42"]


def test_clean_item_refs_keeps_non_duplicate_codes():
    value = {
        "кто_где": "Хорус (c07) с болтером (p07) и мечом (p10); дверь p42",
        "предметы": ["p07", "p42"],
        "держит": ["p07", "p42"],
        "пространство": {
            "initial": {"p42": {"appearance": "c52"}},
        },
        "съемка": {
            "начало": {
                "видимые": [
                    {"код": "p07"},
                    {"код": "p42"},
                ]
            }
        },
    }
    cleaned = _clean_item_refs(
        value,
        {"p42"},
        {"p42": "Дверь каюты Лоргара"},
    )
    assert cleaned["кто_где"] == (
        "Хорус (c07) с болтером (p07) и мечом (p10); "
        "дверь Дверь каюты Лоргара"
    )
    assert cleaned["предметы"] == ["p07"]
    assert cleaned["держит"] == ["p07"]
    assert cleaned["пространство"]["initial"] == {}
    assert cleaned["съемка"]["начало"]["видимые"] == [{"код": "p07"}]
