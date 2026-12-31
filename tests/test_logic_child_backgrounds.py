"""Контракт дочерних фонов «Логики»: валидация, helper, таблица результата.

Покрывает разделы 3, 5 и 9 ТЗ «Логика → дочерние фоны → Локации».
Старый формат (``таймлайн`` без ``дочерние_фоны``/``фон_код``) продолжает
работать без изменений — это отдельно проверяет test_scene_logic_result_tables.py.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app.services.plan_cinema import adaptive_semantic as sem
from app.services.plan_cinema import nodes


def _load_node_tables():
    """Грузим модуль напрямую: ``app.web.__init__`` тянет роутеры и чужие WIP-файлы."""
    path = Path(__file__).resolve().parents[1] / "app" / "web" / "node_tables.py"
    spec = importlib.util.spec_from_file_location("_logic_test_node_tables", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


node_tables = _load_node_tables()

ROOT = "istvaan_ruins_bunkers"
STREET = "istvaan_ruins_bunkers__street"
GALLERY = "istvaan_ruins_bunkers__gallery"
SCENE_INPUT = {"номер": 13, "локация": {"код": ROOT, "название": "руины"}}

CHILDREN = [
    {"код": STREET, "название": "улица перед восточными входами",
     "родитель": ROOT, "что_видно": "обгоревшие каркасы домов и лестницы"},
    {"код": GALLERY, "название": "поперечная галерея за стальными дверями",
     "родитель": ROOT, "что_видно": "красные светильники, скамьи и северный затвор"},
]


def _units_scene(**overrides):
    scene = {
        "номер": 13,
        "место": "руины повстанческого города Истваан III, день",
        "код_локации": ROOT,
        "дочерние_фоны": copy.deepcopy(CHILDREN),
        "единицы": [
            {"порядок": 1, "фон_код": STREET, "тип": "установление", "что_делает": "улица"},
            {"порядок": 2, "фон_код": STREET, "тип": "действие", "что_делает": "Варн идёт к дверям"},
            {"порядок": 3, "фон_код": ROOT, "тип": "действие", "что_делает": "Варн открывает дверь"},
            {"порядок": 4, "фон_код": GALLERY, "тип": "действие", "что_делает": "Варн входит в галерею"},
            {"порядок": 5, "фон_код": GALLERY, "тип": "реплика", "что_делает": "Варн говорит"},
        ],
    }
    scene.update(overrides)
    return {"натянуто": None, "сцены": [scene], "нужно": {}}


# ---------------------------------------------------------------------------
# Валидация и нормализация контракта
# ---------------------------------------------------------------------------


def test_valid_contract_normalizes_and_defaults_missing_background_to_root():
    payload = _units_scene()
    payload["сцены"][0]["единицы"][2].pop("фон_код")  # старые единицы без поля
    result = sem.normalize_logic_payload(payload, scene=SCENE_INPUT)
    assert [row["код"] for row in result["сцены"][0]["дочерние_фоны"]] == [STREET, GALLERY]
    assert [row["фон_код"] for row in result["сцены"][0]["единицы"]] == [
        STREET, STREET, ROOT, GALLERY, GALLERY,
    ]
    assert result["сцены"][0]["код_локации"] == ROOT
    assert result["натянуто"] is None
    assert result["нужно"] == {}
    assert result["сцены"][0]["единицы"][0]["фон_код"] == STREET


def test_extra_scene_from_model_is_dropped_in_favor_of_requested_scene():
    payload = _units_scene()
    extra = copy.deepcopy(payload["сцены"][0])
    extra["номер"] = 14
    extra["код_локации"] = "other_root"
    extra["дочерние_фоны"] = []
    payload["сцены"].append(extra)
    result = sem.normalize_logic_payload(payload, scene=SCENE_INPUT)
    assert [scene["номер"] for scene in result["сцены"]] == [13]
    assert "оставлена запись №13" in result["натянуто"]
    assert "лишние записи отброшены: 14" in result["натянуто"]
    # Исходный ответ модели не мутируем: он ещё нужен для диагностики.
    assert len(payload["сцены"]) == 2


def test_speech_coverage_requires_every_reply_as_separate_unit():
    payload = _units_scene()  # в сцене одна реплика (порядок 5)
    assert sem.speech_coverage_problem(payload, {"реплики": [{"кто": "c01", "текст": "Раз."}]}) is None
    problem = sem.speech_coverage_problem(
        payload,
        {"реплики": [{"кто": "c01", "текст": "Раз."}, {"кто": "c02", "текст": "Понял."}]},
    )
    assert problem is not None
    assert "реплик в РЕЧИ 2, речевых единиц 1" in problem


def test_extra_scenes_without_matching_current_scene_still_fail():
    payload = _units_scene()
    payload["сцены"][0]["номер"] = 98
    payload["сцены"][0]["код_локации"] = "other_root"
    extra = copy.deepcopy(payload["сцены"][0])
    extra["номер"] = 99
    payload["сцены"].append(extra)
    with pytest.raises(ValueError, match="ожидалась одна сцена в сцены, получено 2"):
        sem.normalize_logic_payload(payload, scene=SCENE_INPUT)


def test_controller_after_states_from_units_last_after():
    units = _units_scene()
    units["сцены"][0]["единицы"].append(
        {"порядок": 6, "фон_код": GALLERY, "тип": "действие", "кто_код": "c01",
         "что_делает": "клацнул затвором",
         "после": {"место": "у северного затвора", "поза": "стоит; голова к затвору; руки на рычаге",
                  "держит": ["ключ"]}}
    )
    result = sem.normalize_logic_payload(units, scene=SCENE_INPUT)
    assert result["после_сцены"] == [{
        "код": "c01", "место": "у северного затвора",
        "поза": "стоит; голова к затвору; руки на рычаге", "держит": ["ключ"],
    }]


def test_unknown_unit_background_and_wrong_root_are_errors():
    payload = _units_scene()
    payload["сцены"][0]["единицы"][0]["фон_код"] = ROOT + "__nowhere"
    with pytest.raises(ValueError, match="неизвестный фон_код"):
        sem.normalize_logic_payload(payload, scene=SCENE_INPUT)

    payload = _units_scene()
    payload["сцены"][0]["код_локации"] = "other_root"
    with pytest.raises(ValueError, match="не совпадает с локацией сцены"):
        sem.normalize_logic_payload(payload, scene=SCENE_INPUT)


def test_declared_child_must_be_used_and_codes_unique():
    payload = _units_scene()
    payload["сцены"][0]["единицы"] = [
        unit for unit in payload["сцены"][0]["единицы"] if unit["фон_код"] != GALLERY
    ]
    with pytest.raises(ValueError, match="не использованы"):
        sem.normalize_logic_payload(payload, scene=SCENE_INPUT)

    payload = _units_scene()
    payload["сцены"][0]["дочерние_фоны"].append(copy.deepcopy(CHILDREN[0]))
    with pytest.raises(ValueError, match="повторный код"):
        sem.normalize_logic_payload(payload, scene=SCENE_INPUT)


def test_child_code_must_match_parent_and_chain_must_end_at_scene_root():
    payload = _units_scene()
    payload["сцены"][0]["дочерние_фоны"][1]["код"] = "foreign__gallery"
    payload["сцены"][0]["единицы"][4]["фон_код"] = "foreign__gallery"
    with pytest.raises(ValueError, match="должен начинаться"):
        sem.normalize_logic_payload(payload, scene=SCENE_INPUT)

    payload = _units_scene()
    payload["сцены"][0]["дочерние_фоны"] = [
        {"код": STREET, "название": "улица", "родитель": ROOT, "что_видно": "улица"},
        {"код": STREET + "__side", "название": "боковой сход",
         "родитель": "foreign_root", "что_видно": "сход"},
    ]
    # Боковой сход объявлен, но не использован; ошибка родителя важнее.
    with pytest.raises(ValueError, match="не объявлен|не заканчивается"):
        sem.normalize_logic_payload(payload, scene=SCENE_INPUT)


def test_nested_child_ancestors_are_computed_from_codes():
    nested = ROOT + "__gallery__north_gate"
    payload = _units_scene()
    payload["сцены"][0]["дочерние_фоны"].append(
        {"код": nested, "название": "северный затвор",
         "родитель": GALLERY, "что_видно": "рычаг и створка затвора"}
    )
    payload["сцены"][0]["единицы"].append(
        {"порядок": 6, "фон_код": nested, "тип": "действие", "что_делает": "тянет рычаг"}
    )
    result = sem.normalize_logic_payload(payload, scene=SCENE_INPUT)
    children = sem.child_backgrounds_from_payload(result)
    by_code = {child["code"]: child for child in children}
    assert by_code[STREET]["ancestors"] == [ROOT]
    assert by_code[GALLERY]["ancestors"] == [ROOT]
    assert by_code[nested]["ancestors"] == [ROOT, GALLERY]
    assert by_code[nested]["parent"] == GALLERY
    assert by_code[nested]["scene_numbers"] == [13]
    assert by_code[nested]["child"] is True


def test_artifact_helper_reads_batches_and_nested_envelopes(tmp_path):
    artifact = {
        "сцены": {
            "13": _units_scene(),
            "14": _units_scene(номер=14),
        },
        "статус": "готово",
    }
    path = tmp_path / "scene_logic.json"
    path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
    children = sem.read_child_backgrounds_from_artifact(path)
    by_code = {child["code"]: child for child in children}
    assert set(by_code) == {STREET, GALLERY}
    assert by_code[STREET]["scene_numbers"] == [13, 14]
    assert by_code[STREET]["ancestors"] == [ROOT]
    # Тот же helper работает и с attrs["логика_сцены"] одной сцены.
    one = sem.child_backgrounds_from_payload(_units_scene(), scene_number=13)
    assert {child["code"] for child in one} == {STREET, GALLERY}
    assert sem.read_child_backgrounds_from_artifact(tmp_path / "missing.json") == []


def test_old_timeline_payload_is_not_rejected_by_new_contract():
    legacy = {"начальное_состояние": [], "входы": [], "таймлайн": [{"порядок": 1}]}
    assert sem._is_units_payload(legacy) is False
    # normalize_logic_payload не вызывается для старого формата; helper не падает.
    assert sem.child_backgrounds_from_payload(legacy) == []
    records = sem.scene_records(legacy)
    assert len(records) == 1
    assert records[0]["таймлайн"] == legacy["таймлайн"]


# ---------------------------------------------------------------------------
# Вход «СУЩЕСТВУЮЩИЕ_ДОЧЕРНИЕ_ФОНЫ» и пропуск нового контракта в scene_logic
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scene_logic_returns_normalized_units_and_existing_children_prompt(monkeypatch, tmp_path):
    captured: dict[str, str] = {}

    async def ask_text(project, node_key, prompt, accompany):
        captured["prompt"] = prompt
        return json.dumps(_units_scene(), ensure_ascii=False)

    monkeypatch.setattr(nodes, "_ask_text", ask_text)
    monkeypatch.setattr(nodes, "_render", lambda master, **kw: json.dumps(kw, ensure_ascii=False))

    existing = [{"code": STREET, "name": "улица", "parent": ROOT, "ancestors": [ROOT],
                 "scene_numbers": [13], "child": True}]
    result = await sem.scene_logic(
        tmp_path, "n_excel_gpt_pk_logic", SCENE_INPUT, {"реплики": []}, [], "master",
        "prev", "next", existing_children=existing,
    )
    assert sem._is_units_payload(result)
    assert [unit["фон_код"] for unit in result["сцены"][0]["единицы"]] == [
        STREET, STREET, ROOT, GALLERY, GALLERY,
    ]
    assert "СУЩЕСТВУЮЩИЕ_ДОЧЕРНИЕ_ФОНЫ" in json.loads(captured["prompt"])
    assert STREET in captured["prompt"]


@pytest.mark.asyncio
async def test_scene_logic_rejects_broken_new_contract_and_keeps_legacy(monkeypatch, tmp_path):
    broken = _units_scene()
    broken["сцены"][0]["единицы"][0]["фон_код"] = ROOT + "__nowhere"
    text = json.dumps(broken, ensure_ascii=False)
    monkeypatch.setattr(nodes, "_ask_text", lambda *args, **kwargs: _async(text))
    monkeypatch.setattr(nodes, "_render", lambda master, **kw: "{}")
    with pytest.raises(ValueError, match="неизвестный фон_код"):
        await sem.scene_logic(tmp_path, "logic", SCENE_INPUT, {}, [], "master", "", "")

    legacy_text = json.dumps({"таймлайн": [], "входы": []})
    monkeypatch.setattr(nodes, "_ask_text", lambda *args, **kwargs: _async(legacy_text))
    legacy = await sem.scene_logic(tmp_path, "logic", SCENE_INPUT, {}, [], "master", "", "")
    assert legacy["таймлайн"] == []
    assert legacy["после_сцены"] == []


def _async(value):
    async def inner(*args, **kwargs):
        return value
    return inner()


def test_unwrap_logic_recognizes_units_wrapper():
    wrapped = {"логика": _units_scene()}
    assert sem._is_units_payload(nodes._unwrap_logic(wrapped))
    assert sem._is_units_payload(nodes._unwrap_logic({"сцены": [{"единицы": []}]}))


# ---------------------------------------------------------------------------
# Таблица «Результат»: звенья, подписи фона, дочерние фоны, число действий
# ---------------------------------------------------------------------------


def _units_artifact():
    scene = _units_scene()["сцены"][0]
    scene["начальное_состояние"] = [{"код": "c01", "место": "у входа"}]
    return {"сцены": {"13": _units_scene()}, "статус": "готово"}


def test_result_table_expands_units_with_background_labels_and_action_count():
    result = node_tables.normalize_json(_units_artifact())
    table = next(item for item in result["tables"] if item["id"] == "сцены")
    assert len(table["rows"]) == 5  # каждое звено — своя строка
    assert [row["единицы.порядок"] for row in table["rows"]] == [1, 2, 3, 4, 5]
    assert [row["номер"] for row in table["rows"]] == ["13"] * 5
    assert table["rows"][0]["фон"] == "Дочерний фон: улица перед восточными входами (родитель: istvaan_ruins_bunkers)"
    assert table["rows"][2]["фон"] == "Основной фон: руины повстанческого города Истваан III, день"
    assert table["rows"][3]["фон"] == "Дочерний фон: поперечная галерея за стальными дверями (родитель: istvaan_ruins_bunkers)"
    assert [row["единицы.фон_код"] for row in table["rows"]] == [STREET, STREET, ROOT, GALLERY, GALLERY]
    # Действия: только тип «действие» (установление и реплика не считаются).
    assert table["rows"][0]["действий"] == "Действий: 3"
    assert table["rows"][0]["единицы.тип"] == "установление"
    assert table["rows"][4]["единицы.тип"] == "реплика"
    assert table["rows"][0]["единицы.что_делает"] == "улица"


def test_result_table_lists_child_backgrounds_separately():
    result = node_tables.normalize_json(_units_artifact())
    tables = {item["id"]: item for item in result["tables"]}
    assert set(tables) == {"сцены", "дочерние_фоны"}
    children = tables["дочерние_фоны"]
    assert [column["key"] for column in children["columns"]] == [
        "сцена", "код", "название", "родитель", "что_видно",
    ]
    assert children["rows"] == [
        {"сцена": "13", "код": STREET, "название": "улица перед восточными входами",
         "родитель": ROOT, "что_видно": "обгоревшие каркасы домов и лестницы"},
        {"сцена": "13", "код": GALLERY, "название": "поперечная галерея за стальными дверями",
         "родитель": ROOT, "что_видно": "красные светильники, скамьи и северный затвор"},
    ]
    assert result["params"] == [{"key": "статус", "label": "статус", "value": "готово"}]


def test_result_table_handles_bare_scene_and_envelope_without_children():
    bare = _units_scene()["сцены"][0]
    bare["дочерние_фоны"] = []
    bare["единицы"] = [{"порядок": 1, "фон_код": ROOT, "тип": "действие", "что_делает": "шаг"}]
    result = node_tables.normalize_json(bare)
    assert [item["id"] for item in result["tables"]] == ["сцены"]
    assert result["tables"][0]["rows"][0]["фон"] == "Основной фон: руины повстанческого города Истваан III, день"
    assert result["tables"][0]["rows"][0]["действий"] == "Действий: 1"

    # Старый формат рядом с новым не ломает таблицу: у старой сцены таймлайн.
    mixed = {
        "сцены": {
            "1": {"таймлайн": [{"порядок": 1, "что_делает": "Старое"}]},
            "13": _units_scene(),
        }
    }
    table = next(item for item in node_tables.normalize_json(mixed)["tables"] if item["id"] == "сцены")
    assert [row["номер"] for row in table["rows"]] == ["1", "13", "13", "13", "13", "13"]
    assert table["rows"][0]["таймлайн.что_делает"] == "Старое"
    assert table["rows"][1]["единицы.что_делает"] == "улица"
