"""Приём сценария в произвольной форме: логика-приём и Диалоги по логике.

Проверки без БД, LLM и живого сервера:
* чистые функции ``scene_intake``: очистка готовой речи, коды, режимы, речь;
* JSON-спека стартовой группы ``scenario_intake_start`` и её регистрация;
* промты ``logic_intake_v1`` / ``dialogues_lf`` на месте и с нужными входами;
* ошибка пустого входа у ``_run_intake`` до вызова модели.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import node_groups
from app.services.plan_cinema import nodes, scene_intake

REPO = Path(__file__).resolve().parents[1]
GROUP_PATH = REPO / "node_groups" / "scenario_intake_start.json"
PROMPT_DIR = REPO / "templates" / "node_groups" / "plan_cinema"


def _ready(text: str, who: str, emotion: str = "", to: str = "") -> dict:
    out = {
        "режим": "готово",
        "кто": who,
        "текст": text,
        "эмоция": emotion,
        "источник": {"цитата": f"— {text}"},
    }
    if to:
        out["кому"] = to
    return out


def _task(goal: str, who: str, emotion: str = "") -> dict:
    return {"режим": "задача", "кто": who, "задача": goal, "текст": "", "эмоция": emotion}


def _scene(units: list[dict], chars: list[str] | None = None) -> dict:
    return {
        "номер": 1,
        "сцена": "Ночью в мастерской часовщика курьер приносит заказ.",
        "событие": "курьер приносит заказ",
        "место": "мастерская часовщика, ночь",
        "код_локации": "masterskaya",
        "единицы": units,
        "нужно": {
            "персонажи": [
                {"код": "c09", "имя": "Игнат", "роль": "часовщик", "режим": "частично",
                 "готово": {"роль": "часовщик"}, "задача": "внешность и голос", "сцены": [1]},
                {"код": "c03", "имя": "курьер", "роль": "курьер", "режим": "задача",
                 "готово": {}, "задача": "внешность и голос", "сцены": [1]},
            ]
            if chars is None
            else [{"код": f"c{i:02d}", "имя": name, "режим": "готово", "сцены": [1]} for i, name in enumerate(chars, 1)],
            "предметы": [
                {"код": "p07", "название": "часы", "режим": "задача", "задача": "описание", "сцены": [1]}
            ],
            "места": [
                {"код": "masterskaya", "название": "мастерская часовщика, ночь", "режим": "частично",
                 "задача": "паспорт", "сцены": [1]}
            ],
        },
    }


# ── Чистка речи ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("— Мастер, заказ готов?", "Мастер, заказ готов?"),
        ("– Мастер, заказ готов?", "Мастер, заказ готов?"),
        ("«Мастер, заказ готов?»", "Мастер, заказ готов?"),
        ('"Мастер, заказ готов?"', "Мастер, заказ готов?"),
        ("(улыбаясь) Привет.", "Привет."),
        ("[шёпотом] Уходи.", "Уходи."),
        ("— (пауза) Уходи.", "Уходи."),
        ("Ну — попробуй.", "Ну — попробуй."),
        ("   ", ""),
    ],
)
def test_clean_spoken_text(raw: str, expected: str):
    assert scene_intake.clean_spoken_text(raw) == expected


# ── Нормализация ответа логики ──────────────────────────────────────────────


def test_normalize_assigns_contiguous_codes_and_keeps_ready_words():
    payload = {
        "сцены": [
            _scene(
                [
                    {"порядок": 1, "тип": "установление", "кто": "Игнат", "что_делает": "чинит часы"},
                    {
                        "порядок": 2,
                        "тип": "реплика",
                        "кто": "курьер",
                        "что_делает": "протягивает свёрток",
                        "слова": _ready("— Мастер, заказ готов?", "курьер", to="Игнат"),
                    },
                ]
            )
        ]
    }
    artifact = scene_intake.normalize_intake(payload, "Ночью в мастерской часовщика курьер приносит заказ.")
    assert artifact["версия"] == "intake-1"
    scene = artifact["сцены"]["1"]
    assert scene["персонажи"] == ["c01", "c02"]
    assert scene["код_локации"] == "loc_masterskaya"
    assert [row["код"] for row in scene["нужно"]["персонажи"]] == ["c01", "c02"]
    assert [row["код"] for row in scene["нужно"]["предметы"]] == ["p01"]
    assert scene["нужно"]["места"][0]["код"] == "loc_masterskaya"
    units = scene["единицы"]
    assert units[1]["кто_код"] == "c02"
    assert units[1]["слова"]["кто"] == "c02"
    assert units[1]["слова"]["кому"] == "c01"
    assert units[1]["слова"]["текст"] == "Мастер, заказ готов?"
    assert artifact["покрытие"]["реплик_готово"] == 1
    assert artifact["покрытие"]["реплик_задача"] == 0
    # Задачи достроены из режимов «частично»/«задача».
    task_ids = {task["ид"] for task in scene["задачи"]}
    assert {"s1-c-01", "s1-c-02", "s1-i-01", "s1-l-01"} <= task_ids


def test_normalize_rejects_empty_scenes():
    with pytest.raises(ValueError, match="нет сцен"):
        scene_intake.normalize_intake({"сцены": []}, "текст")


def test_normalize_maps_item_code_refs_to_names_and_canonical_codes():
    payload = {
        "сцены": [
            _scene(
                [
                    {
                        "порядок": 1,
                        "тип": "действие",
                        "кто": "Игнат",
                        "что_делает": "берёт часы",
                        "предметы": [{"код": "p07"}, "часы"],
                    }
                ]
            )
        ]
    }
    artifact = scene_intake.normalize_intake(payload, "Игнат берёт часы.")
    scene = artifact["сцены"]["1"]
    assert scene["предметы"] == ["часы"]
    assert scene["единицы"][0]["предметы"] == ["часы"]
    assert scene["единицы"][0]["предметы_коды"] == ["p01"]
    assert scene["нужно"]["предметы"][0]["код"] == "p01"


def test_normalize_accepts_dict_scenes_and_derives_scene_from_units():
    payload = {
        "сцены": {
            "1": {
                "сцена": "Фрагмент.",
                "место": "двор, утро",
                "единицы": [
                    {"порядок": 1, "тип": "действие", "кто": "стражник", "что_делает": "отворяет ворота"}
                ],
                "нужно": {
                    "персонажи": [{"код": "c01", "имя": "стражник", "режим": "готово"}],
                    "места": [{"код": "loc_dvor", "название": "двор, утро", "режим": "готово"}],
                },
            }
        }
    }
    artifact = scene_intake.normalize_intake(payload, "Фрагмент. Стражник отворяет ворота.")
    scene = artifact["сцены"]["1"]
    assert scene["номер"] == 1
    assert scene["событие"] == "стражник отворяет ворота"
    assert scene["сцена"] == "Фрагмент."
    assert scene["персонажи"] == ["c01"]
    assert scene["код_локации"].startswith("loc_")


# ── Речь: готовое vs задача ─────────────────────────────────────────────────


def test_build_speech_ready_only_without_llm():
    scene = scene_intake.normalize_intake(
        _payload(
            [
                {"порядок": 1, "тип": "реплика", "кто": "курьер", "что_делает": "спрашивает",
                 "слова": _ready("— Мастер, заказ готов?", "курьер", "надежда")},
                {"порядок": 2, "тип": "реплика", "кто": "Игнат", "что_делает": "кивает",
                 "слова": _ready("— Почти. Ждите.", "Игнат", "устало")},
            ]
        ),
        "текст",
    )["сцены"]["1"]
    assert scene_intake.speech_needs_llm(scene) is False
    speech = scene_intake.build_scene_speech(scene, None)
    assert speech["тип"] == "диалог"
    assert [row["текст"] for row in speech["реплики"]] == ["Мастер, заказ готов?", "Почти. Ждите."]
    assert [row["кто"] for row in speech["реплики"]] == ["c02", "c01"]
    assert [row["эмоция"] for row in speech["реплики"]] == ["надежда", "устало"]


def test_build_speech_keeps_ready_words_when_llm_tries_to_rewrite():
    scene = scene_intake.normalize_intake(
        _payload(
            [
                {"порядок": 1, "тип": "реплика", "кто": "курьер", "что_делает": "спрашивает",
                 "слова": _ready("— Мастер, заказ готов?", "курьер")},
                {"порядок": 2, "тип": "реплика", "кто": "Игнат", "что_делает": "кивает",
                 "слова": _task("велеть курьеру подождать", "Игнат")},
            ]
        ),
        "текст",
    )["сцены"]["1"]
    assert scene_intake.speech_needs_llm(scene) is True
    llm = {
        1: {"текст": "ПЕРЕПИСАНО", "эмоция": "надежда"},
        2: {"текст": "Подождите здесь.", "эмоция": "устало"},
    }
    speech = scene_intake.build_scene_speech(scene, llm)
    assert speech["тип"] == "диалог"
    assert speech["реплики"][0]["текст"] == "Мастер, заказ готов?"
    assert speech["реплики"][1]["текст"] == "Подождите здесь."
    assert speech["реплики"][1]["эмоция"] == "устало"


def test_build_speech_task_without_llm_text_fails():
    scene = scene_intake.normalize_intake(
        _payload(
            [
                {"порядок": 1, "тип": "реплика", "кто": "Игнат", "что_делает": "велит",
                 "слова": _task("велеть ждать", "Игнат")},
            ]
        ),
        "текст",
    )["сцены"]["1"]
    with pytest.raises(ValueError, match="не дала текста"):
        scene_intake.build_scene_speech(scene, {1: {"эмоция": "строго"}})


def test_build_speech_merges_same_speaker_into_monologue():
    scene = scene_intake.normalize_intake(
        _payload(
            [
                {"порядок": 1, "тип": "реплика", "кто": "Игнат", "что_делает": "говорит",
                 "слова": _ready("— Слушай.", "Игнат", "строго")},
                {"порядок": 2, "тип": "реплика", "кто": "Игнат", "что_делает": "продолжает",
                 "слова": _ready("— Это важно.", "Игнат", "строго")},
            ]
        ),
        "текст",
    )["сцены"]["1"]
    speech = scene_intake.build_scene_speech(scene, None)
    assert speech["тип"] == "монолог"
    assert speech["реплики"] == [{"кто": "c01", "текст": "Слушай. Это важно.", "эмоция": "строго"}]


def test_build_speech_no_speech_is_none():
    scene = scene_intake.normalize_intake(
        _payload([{"порядок": 1, "тип": "действие", "кто": "Игнат", "что_делает": "чинит часы"}]),
        "текст",
    )["сцены"]["1"]
    assert scene_intake.speech_needs_llm(scene) is False
    assert scene_intake.build_scene_speech(scene, None) == {"тип": "нет", "реплики": []}


def test_normalize_speech_reply_accepts_list_and_scene_wrapper():
    flat = {"реплики": [{"порядок": 2, "кто": "c01", "текст": "Ок", "эмоция": "сухо"}]}
    assert scene_intake.normalize_speech_reply(flat)[2]["эмоция"] == "сухо"
    nested = {"сцена": {"реплики": [{"порядок": 1, "эмоция": "тихо"}]}}
    assert scene_intake.normalize_speech_reply(nested)[1]["эмоция"] == "тихо"
    assert scene_intake.normalize_speech_reply({"реплики": []}) == {}


def _payload(units: list[dict]) -> dict:
    return {"сцены": [_scene(units)]}


# ── Батчи по сценам ─────────────────────────────────────────────────────────


def test_split_scenario_batches_by_headings():
    source = (
        "ПРЕДИСЛОВИЕ. Мадара и Сукуна.\n\n"
        "СЦЕНА 1. ПРИЗЫВ\nМадара стоит у храма.\n\n"
        "СЦЕНА 2. ВОПЛОЩЕНИЕ\nСукуна выходит из тени.\n"
    )
    plan = scene_intake.split_scenario_batches(source)
    assert plan["режим"] == "scenes"
    assert "ПРЕДИСЛОВИЕ" in plan["preface"]
    assert [b["label"] for b in plan["batches"]] == [
        "сцена 1 · СЦЕНА 1. ПРИЗЫВ",
        "сцена 2 · СЦЕНА 2. ВОПЛОЩЕНИЕ",
    ]
    assert plan["batches"][0]["text"].startswith("СЦЕНА 1. ПРИЗЫВ")
    assert "Сукуна" not in plan["batches"][0]["text"]
    assert "СЦЕНА 2" not in plan["batches"][0]["text"]


def test_split_scenario_batches_without_headings_falls_back_to_parts():
    source = "\n\n".join(["А" * 250] * 5)
    plan = scene_intake.split_scenario_batches(source, max_chars=600)
    assert plan["режим"] == "parts"
    assert plan["preface"] == ""
    assert len(plan["batches"]) >= 2
    assert "".join(b["text"] for b in plan["batches"]).count("А") == 1250


def test_merge_batches_maps_local_codes_by_names():
    batch1 = {
        "сцены": [
            {
                "номер": 1,
                "сцена": "Мадара стоит у храма.",
                "событие": "Мадара у храма",
                "место": "разрушенный храм",
                "код_локации": "loc_temple",
                "персонажи": ["c01", "c02"],
                "предметы": ["p01"],
                "единицы": [
                    {
                        "порядок": 1,
                        "тип": "реплика",
                        "кто": "Мадара",
                        "кто_код": "c01",
                        "что_делает": "говорит",
                        "предметы": [{"код": "p01"}],
                        "слова": {"режим": "готово", "кто": "c01", "кому": "c02",
                                  "текст": "— Уходи.", "эмоция": ""},
                    }
                ],
                "нужно": {
                    "персонажи": [
                        {"код": "c01", "имя": "Мадара", "режим": "готово"},
                        {"код": "c02", "имя": "Сукуна", "режим": "готово"},
                    ],
                    "предметы": [{"код": "p01", "название": "меч", "режим": "частично"}],
                    "места": [{"код": "loc_temple", "название": "разрушенный храм", "режим": "частично"}],
                },
                "задачи": [{"ид": "s1-c-01", "кому": "персонажи", "цель": "x"}],
            }
        ]
    }
    batch2 = {
        "сцены": [
            {
                "номер": 1,
                "сцена": "Сукуна выходит на площадь.",
                "событие": "Сукуна на площади",
                "место": "площадь",
                "код_локации": "loc_square",
                "персонажи": ["c01", "c02"],
                "предметы": ["p01"],
                "единицы": [
                    {
                        "порядок": 1,
                        "тип": "реплика",
                        "кто": "Сукуна",
                        "кто_код": "c01",
                        "что_делает": "отвечает",
                        "предметы": ["p01"],
                        "слова": {"режим": "готово", "кто": "c01", "кому": "c02",
                                  "текст": "— Попробуй.", "эмоция": ""},
                    }
                ],
                "нужно": {
                    "персонажи": [
                        {"код": "c01", "имя": "Сукуна", "режим": "готово"},
                        {"код": "c02", "имя": "Мадара", "режим": "готово"},
                    ],
                    "предметы": [{"код": "p01", "название": "меч", "режим": "частично"}],
                    "места": [{"код": "loc_square", "название": "площадь", "режим": "частично"}],
                },
                "задачи": [{"ид": "s1-c-01", "кому": "персонажи", "цель": "y"}],
            }
        ]
    }
    merged = scene_intake.merge_intake_batches([batch1, batch2])
    assert [scene["номер"] for scene in merged] == [1, 2]
    assert merged[0]["нужно"]["персонажи"][0]["код"] == "Мадара"
    assert merged[1]["единицы"][0]["кто"] == "Сукуна"
    artifact = scene_intake.normalize_intake({"сцены": merged}, "текст")
    scenes = artifact["сцены"]
    assert [scenes[key]["код_локации"] for key in ("1", "2")] == [
        scenes["1"]["код_локации"],
        scenes["2"]["код_локации"],
    ]
    assert len({scenes["1"]["код_локации"], scenes["2"]["код_локации"]}) == 2
    assert scenes["1"]["персонажи"] == ["c01", "c02"]
    assert scenes["1"]["единицы"][0]["кто_код"] == "c01"  # Мадара
    assert scenes["2"]["единицы"][0]["кто_код"] == "c02"  # Сукуна (в батче был c01)
    assert scenes["1"]["единицы"][0]["слова"]["кому"] == "c02"
    assert scenes["2"]["единицы"][0]["слова"]["кому"] == "c01"
    assert scenes["1"]["единицы"][0]["слова"]["текст"] == "Уходи."
    assert scenes["2"]["единицы"][0]["слова"]["текст"] == "Попробуй."
    assert [row["код"] for row in scenes["1"]["нужно"]["предметы"]] == ["p01"]
    assert [row["код"] for row in scenes["1"]["нужно"]["места"]] == [scenes["1"]["код_локации"]]
    assert {t["ид"] for t in scenes["1"]["задачи"]} >= {"s1-i-01", "s1-l-01"}
    assert {t["ид"] for t in scenes["2"]["задачи"]} >= {"s2-i-01", "s2-l-01"}


def test_batch_payload_problems_catches_codes_and_collective():
    payload = {
        "сцены": [
            {
                "номер": 1,
                "сцена": "x",
                "единицы": [{"порядок": 1, "тип": "действие", "кто": "Мадара", "предметы": ["p01"]}],
                "нужно": {
                    "персонажи": [
                        {"код": "c01", "имя": "Мадара Учиха"},
                        {"код": "c02", "имя": "Сукуна"},
                        {"код": "c03", "имя": "Мадара Учиха и Сукуна"},
                    ],
                    "предметы": [{"код": "p01", "название": "p01"}],
                    "места": [],
                },
            }
        ]
    }
    problems = scene_intake.batch_payload_problems(payload)
    joined = " | ".join(problems)
    assert "коллективный персонаж" in joined
    assert "предмет без названия" in joined
    # Незаявленный в нужно.предметы код в кадре больше не принимается.
    assert "не заявлен в нужно.предметы" in joined
    assert scene_intake.batch_payload_problems({"сцены": []}) == ["в ответе батча нет сцен"]


def test_batch_problems_catches_semicolon_collective():
    """«Мадара Учиха; Сукуна» (v2, сцена 6) — коллективный персонаж, а не имя."""
    payload = {
        "сцены": [
            {
                "номер": 1,
                "сцена": "x",
                "единицы": [],
                "нужно": {
                    "персонажи": [
                        {"код": "c01", "имя": "Мадара Учиха"},
                        {"код": "c02", "имя": "Сукуна"},
                        {"код": "c06", "имя": "Мадара Учиха; Сукуна"},
                    ],
                    "предметы": [],
                    "места": [],
                },
            }
        ]
    }
    problems = scene_intake.batch_payload_problems(payload)
    assert any("коллективный персонаж" in item and "Мадара Учиха; Сукуна" in item for item in problems)


def test_batch_problems_allows_declared_item_codes_in_units_and_maps_them():
    """Ссылка кодом в единице допустима, если код объявлен в нужно.предметы.

    P12 v2 (62k, 38 шотов): модель вернула p01… в «единицах», все 10 батчей
    отклонялись как «предмет кодом» и уходили в повтор. После сведения код
    должен стать названием из нужно.предметы.
    """
    payload = {
        "сцены": [
            {
                "номер": 1,
                "сцена": "СЦЕНА 9",
                "код_локации": "loc_perekrestok_sibui",
                "единицы": [
                    {
                        "порядок": 1,
                        "тип": "действие",
                        "кто": "Сукуна",
                        "кто_код": "c01",
                        "фон_код": "loc_perekrestok_sibui",
                        "предметы": ["p01", "p02"],
                    }
                ],
                "нужно": {
                    "персонажи": [{"код": "c01", "имя": "Сукуна"}],
                    "предметы": [
                        {"код": "p01", "название": "Меч Мадары", "режим": "частично"},
                        {"код": "p02", "название": "Ножны меча", "режим": "частично"},
                    ],
                    "места": [
                        {
                            "код": "loc_perekrestok_sibui",
                            "название": "Перекрёсток Сибуи",
                            "режим": "частично",
                        }
                    ],
                },
            }
        ]
    }
    assert scene_intake.batch_payload_problems(payload) == []
    merged = scene_intake.merge_intake_batches([payload])
    assert merged[0]["единицы"][0]["предметы"] == ["Меч Мадары", "Ножны меча"]
    # Необъявленный код по-прежнему отклоняется.
    payload["сцены"][0]["единицы"][0]["предметы"] = ["p01", "p99"]
    problems = scene_intake.batch_payload_problems(payload)
    assert any("p99" in item and "не заявлен" in item for item in problems)
    # Код вместо названия в самом «нужно.предметы» — тоже ошибка.
    payload["сцены"][0]["нужно"]["предметы"][0]["название"] = "p01"
    payload["сцены"][0]["единицы"][0]["предметы"] = ["p01"]
    problems = scene_intake.batch_payload_problems(payload)
    assert any("предмет без названия" in item for item in problems)


def test_normalize_child_parent_no_autoadd_root_place_and_items():
    payload = {
        "сцены": [
            {
                "номер": 5,
                "сцена": "Клоны расходятся.",
                "место": "Перекрёсток Сибуи, ночь",
                "код_локации": "loc_perekrestok_sibui",
                "единицы": [
                    {
                        "порядок": 1,
                        "тип": "действие",
                        "кто": "Мадара Учиха",
                        "фон_код": "loc_old_street",
                        "предметы": ["Меч Мадары", "Колонна портика"],
                        "что_делает": "Мадара и два клона расходятся.",
                    }
                ],
                "нужно": {
                    "персонажи": [
                        {"код": "c02", "имя": "Мадара Учиха", "режим": "готово"},
                        {
                            "код": "c04",
                            "имя": "Мадара Учиха (глиняное тело)",
                            "родитель": "c02",
                            "что_изменилось": "бесформенное глиняное тело",
                            "режим": "готово",
                        },
                    ],
                    "предметы": [
                        {"код": "p01", "название": "Меч Мадары", "режим": "готово"},
                        {"код": "p02", "название": "Ножны меча", "режим": "готово"},
                    ],
                    "места": [
                        {"код": "loc_perekrestok_sibui", "название": "Перекрёсток Сибуи", "режим": "готово"},
                        {"код": "loc_severnyy_prohod", "название": "Северный проход", "режим": "готово"},
                    ],
                },
            }
        ]
    }
    artifact = scene_intake.normalize_intake(payload, "Клоны расходятся.")
    scene = artifact["сцены"]["1"]
    codes = [row["код"] for row in scene["нужно"]["персонажи"]]
    # normalize перенумеровывает из первого появления: основа c01, дочерний c02.
    assert codes == ["c01", "c02"]
    base = next(row for row in scene["нужно"]["персонажи"] if row["код"] == "c01")
    child = next(row for row in scene["нужно"]["персонажи"] if row["код"] == "c02")
    assert base["имя"] == "Мадара Учиха" and base["родитель"] == ""
    assert child["родитель"] == "c01"
    assert child["что_изменилось"] == "бесформенное глиняное тело"
    # Клоны/самовольные актёры не появляются: в кадре только заявленная основа.
    assert scene["персонажи"] == ["c01", "c02"]
    assert scene["единицы"][0]["кто_код"] == "c01"
    assert "c05" not in codes and "c06" not in codes
    # Незаявленный предмет отброшен, заявленный остался; дублей нет.
    assert scene["единицы"][0]["предметы"] == ["Меч Мадары"]
    assert scene["единицы"][0]["предметы_вне_реестра"] == ["Колонна портика"]
    assert [row["название"] for row in scene["нужно"]["предметы"]] == ["Меч Мадары", "Ножны меча"]
    # Один корень: зона-«северный проход» не стала локацией, фон_код = корень.
    assert [row["код"] for row in scene["нужно"]["места"]] == ["loc_perekrestok_sibui"]
    assert scene["единицы"][0]["фон_код"] == "loc_perekrestok_sibui"
    assert scene["единицы"][0]["фон_код_исходный"] == "loc_old_street"


def test_batch_problems_accepts_child_variant_and_rejects_broken_contract():
    base = {
        "сцены": [
            {
                "номер": 1,
                "сцена": "Глина поднимается.",
                "код_локации": "loc_razrushennyy_hram",
                "единицы": [
                    {"порядок": 1, "тип": "действие", "кто": "c04", "кто_код": "c04",
                     "фон_код": "loc_razrushennyy_hram", "предметы": []}
                ],
                "нужно": {
                    "персонажи": [
                        {"код": "c02", "имя": "Мадара Учиха"},
                        {"код": "c04", "имя": "Мадара Учиха (глиняное тело)",
                         "родитель": "c02", "что_изменилось": "бесформенное глиняное тело"},
                    ],
                    "предметы": [],
                    "места": [{"код": "loc_razrushennyy_hram", "название": "Разрушенный храм"}],
                },
            }
        ]
    }
    assert scene_intake.batch_payload_problems(base) == []
    bad = json.loads(json.dumps(base))
    bad["сцены"][0]["нужно"]["персонажи"][1]["что_изменилось"] = ""
    assert any("что_изменилось" in p for p in scene_intake.batch_payload_problems(bad))
    bad2 = json.loads(json.dumps(base))
    bad2["сцены"][0]["нужно"]["персонажи"][1]["родитель"] = "c99"
    assert any("родитель" in p and "не заявлен" in p for p in scene_intake.batch_payload_problems(bad2))


def test_batch_problems_catches_clone_and_non_item_part():
    payload = {
        "сцены": [
            {
                "номер": 5,
                "сцена": "x",
                "код_локации": "loc_perekrestok_sibui",
                "единицы": [
                    {"порядок": 1, "тип": "действие", "кто": "c02", "кто_код": "c02",
                     "фон_код": "loc_perekrestok_sibui", "предметы": ["p01"]}
                ],
                "нужно": {
                    "персонажи": [
                        {"код": "c02", "имя": "Мадара Учиха"},
                        {"код": "c04", "имя": "Северный клон Мадары"},
                    ],
                    "предметы": [{"код": "p01", "название": "Колонна портика"}],
                    "места": [
                        {"код": "loc_perekrestok_sibui", "название": "Перекрёсток Сибуи"}
                    ],
                },
            }
        ]
    }
    joined = " | ".join(scene_intake.batch_payload_problems(payload))
    assert "клон/копия" in joined
    assert "не предмет" in joined and "Колонн" in joined


def test_cast_helpers_preserve_ready_and_skip_collective():
    known = {"мадара учиха", "сукуна"}
    assert nodes._collective_parts("Мадара Учиха и Сукуна", known) == [
        "Мадара Учиха", "Сукуна"
    ]
    # v2: модель вернула коллективную запись через «;» — её тоже надо ловить.
    assert nodes._collective_parts("Мадара Учиха; Сукуна", known) == [
        "Мадара Учиха", "Сукуна"
    ]
    assert nodes._collective_parts("Мадара Учиха, Сукуна", known) == [
        "Мадара Учиха", "Сукуна"
    ]
    assert nodes._collective_parts("Мадара Учиха", known) == []
    look, clothes, rules = nodes._ready_buckets(
        {
            "волосы": "Длинные чёрные волосы.",
            "одежда": "Красный доспех.",
            "оружие": "Меч в правой руке.",
        }
    )
    assert look == ["Длинные чёрные волосы."]
    assert clothes == ["Красный доспех."]
    assert rules == ["Меч в правой руке."]
    assert nodes._ensure_ready_in_field("Красный доспех.", clothes) == "Красный доспех."
    assert "Красный доспех." in nodes._ensure_ready_in_field("", clothes)


def test_run_intake_uses_scene_batches(monkeypatch, tmp_path):
    import asyncio
    import json as _json

    source = (
        "ПРЕДИСЛОВИЕ. Мадара и Сукуна.\n\n"
        "СЦЕНА 1. ПРИЗЫВ\nМадара стоит у храма.\n\n"
        "СЦЕНА 2. ВОПЛОЩЕНИЕ\nСукуна выходит из тени.\n"
    )
    project = SimpleNamespace(
        id=99, topic=source, title="тест", meta={}, data_dir=tmp_path
    )
    prompts: list[str] = []

    async def fake_ask_json(proj, node_key, prompt, accompanying):
        prompts.append(prompt)
        if "1 из 2" in prompt:
            name = "Мадара"
        else:
            name = "Сукуна"
        return {
            "сцены": [
                {
                    "номер": 1,
                    "сцена": f"{name} в кадре.",
                    "событие": f"{name} действует",
                    "место": "храм",
                    "код_локации": "loc_temple",
                    "единицы": [
                        {"порядок": 1, "тип": "действие", "кто": name,
                         "что_делает": "стоит", "фон_код": "loc_temple"}
                    ],
                    "нужно": {
                        "персонажи": [{"код": "c01", "имя": name, "режим": "готово"}],
                        "предметы": [],
                        "места": [{"код": "loc_temple", "название": "храм", "режим": "готово"}],
                    },
                }
            ]
        }

    monkeypatch.setattr(nodes, "_ask_json", fake_ask_json)
    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "КОНТЕКСТ={{КОНТЕКСТ}}|БАТЧ={{БАТЧ}}|СЦЕНАРИЙ={{СЦЕНАРИЙ}}")

    captured: dict = {}

    async def fake_cells(session, project, raw_scenes, step1):
        captured["raw_scenes"] = raw_scenes
        return []

    monkeypatch.setattr(nodes, "_ensure_scene_cells", fake_cells)

    class FakeApply:
        def save_artifact(self, project, node_key, name, payload):
            path = tmp_path / name
            path.write_text(_json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return path

    monkeypatch.setattr(nodes, "_apply", lambda: FakeApply())

    class FakeSession:
        async def commit(self):
            pass

    from app.services.node_progress import progress_path, track_node_progress

    node_key = "n_excel_gpt_pk_intake"
    with track_node_progress(project, node_key, scope=(7, "2026-12-21T20:00:00")):
        result = asyncio.run(
            nodes._run_intake(FakeSession(), project, node_key=node_key)
        )
    saved_progress = _json.loads(
        progress_path(project, node_key).read_text(encoding="utf-8")
    )
    assert saved_progress["batched"] is True
    assert saved_progress["total"] == 2
    assert saved_progress["done"] == 2.0
    assert len(prompts) == 2
    assert all("ПРЕДИСЛОВИЕ" in p for p in prompts)
    assert "1 из 2" in prompts[0] and "2 из 2" in prompts[1]
    assert "батчей 2" in result.reply_text
    assert len(captured["raw_scenes"]) == 2
    assert captured["raw_scenes"][0]["персонажи"] == ["c01"]
    assert captured["raw_scenes"][1]["персонажи"] == ["c02"]
    artifact = _json.loads((tmp_path / "scene_logic.json").read_text(encoding="utf-8"))
    assert artifact["батчи"]["всего"] == 2
    assert artifact["покрытие"]["сцен"] == 2


# ── Группа и регистрация нод ────────────────────────────────────────────────


def test_start_group_payload_is_valid():
    raw = json.loads(GROUP_PATH.read_text(encoding="utf-8"))
    assert node_groups.validate_group_payload(raw) == []
    group = node_groups._group_from_dict(raw, builtin=False)
    assert group.group_id == "scenario_intake_start"
    assert [node.local_key for node in group.nodes] == [
        "n_topic_0_scenario",
        "n_excel_gpt_pk_intake",
        "n_excel_gpt_pk_dialogues_lf",
        "n_excel_gpt_pk_cast_lf",
        "n_excel_gpt_pk_items_lf",
        "n_excel_gpt_pk_locations_lf",
        "n_excel_gpt_pk_space_lf",
        "n_excel_gpt_pk_shots_lf",
        "n_excel_gpt_pk_audit_lf",
        "n_excel_gpt_pk_logic_audit",
        # Ноды генерации изображений из P7 «очередной тест 2» (21.12.2026).
        "n_hero_2",
        "n_items_1795037706106",
        "n_locations",
    ]
    assert group.entry_keys == ("n_topic_0_scenario",)
    assert group.exit_key == "n_excel_gpt_pk_logic_audit"
    assert group.project_meta == {"source_mode": "plan"}
    assert list(group.internal_edges) == [
        ("n_topic_0_scenario", "n_excel_gpt_pk_intake", "after"),
        ("n_excel_gpt_pk_intake", "n_excel_gpt_pk_dialogues_lf", "after"),
        ("n_excel_gpt_pk_dialogues_lf", "n_excel_gpt_pk_cast_lf", "after"),
        ("n_excel_gpt_pk_cast_lf", "n_excel_gpt_pk_items_lf", "after"),
        ("n_excel_gpt_pk_items_lf", "n_excel_gpt_pk_locations_lf", "after"),
        ("n_excel_gpt_pk_locations_lf", "n_excel_gpt_pk_space_lf", "after"),
        ("n_excel_gpt_pk_space_lf", "n_excel_gpt_pk_shots_lf", "after"),
        ("n_excel_gpt_pk_shots_lf", "n_excel_gpt_pk_audit_lf", "after"),
        ("n_excel_gpt_pk_audit_lf", "n_excel_gpt_pk_logic_audit", "after"),
        ("n_excel_gpt_pk_cast_lf", "n_hero_2", "after"),
        ("n_excel_gpt_pk_items_lf", "n_items_1795037706106", "after"),
        ("n_excel_gpt_pk_locations_lf", "n_locations", "after"),
    ]
    # 9 · Камера в группу не входит (решение пользователя 21.12.2026).
    assert "n_excel_gpt_pk_camera" not in [node.local_key for node in group.nodes]
    by_key = {node.local_key: node for node in group.nodes}
    assert by_key["n_hero_2"].node_type == "hero"
    assert by_key["n_hero_2"].model_id == "gpt-image-2"
    assert by_key["n_items_1795037706106"].node_type == "items"
    assert by_key["n_locations"].node_type == "locations"


def test_locations_lf_restart_archives_spatial_plan(tmp_path):
    """Полный перезапуск locations_lf обязан убрать spatial-кэш, иначе LLM не зовётся."""
    from types import SimpleNamespace

    from app.services import excel_gpt_node

    project = SimpleNamespace(data_dir=tmp_path, meta={})
    upload = tmp_path / "excel_gpt_uploads" / "n_excel_gpt_pk_locations_lf"
    upload.mkdir(parents=True)
    (upload / "locations.json").write_text("{}", encoding="utf-8")
    (upload / "gpt_reply.txt").write_text("old", encoding="utf-8")
    (tmp_path / "spatial-layout-v1.json").write_text("{}", encoding="utf-8")

    removed = excel_gpt_node.wipe_node_result_outputs(project, "n_excel_gpt_pk_locations_lf")

    assert "spatial-layout-v1.json" in removed
    assert "locations.json" in removed
    assert not (tmp_path / "spatial-layout-v1.json").exists()
    assert not (upload / "locations.json").exists()
    assert list(tmp_path.glob("spatial-layout-v1.json.bak_restart_*"))
    # Старый ключ тоже продолжает работать.
    (tmp_path / "spatial-layout-v1.json").write_text("{}", encoding="utf-8")
    removed_old = excel_gpt_node.wipe_node_result_outputs(project, "n_excel_gpt_pk_locations")
    assert "spatial-layout-v1.json" in removed_old


def test_full_restart_clears_space_and_shots_caches(tmp_path):
    """Перезапуск Шотов/Пространства не должен оставлять adaptive-кэш и старые файлы."""
    from app.services import excel_gpt_node

    project = SimpleNamespace(data_dir=tmp_path, meta={})
    shots_dir = tmp_path / "excel_gpt_uploads" / "n_excel_gpt_pk_shots_lf"
    shots_dir.mkdir(parents=True)
    for name in ("shots.json", "shots-scene-001-candidate.json", "gpt_reply.txt"):
        (shots_dir / name).write_text("{}", encoding="utf-8")
    for root in ("shots-adaptive", "shots-received"):
        (tmp_path / root / "digest").mkdir(parents=True)
        (tmp_path / root / "digest" / "scene-1.json").write_text("{}", encoding="utf-8")

    removed = excel_gpt_node.wipe_node_result_outputs(project, "n_excel_gpt_pk_shots_lf")
    assert "shots.json" in removed
    assert "shots-scene-001-candidate.json" in removed
    assert "shots-adaptive" in removed and "shots-received" in removed
    assert not (tmp_path / "shots-adaptive").exists()
    assert not (tmp_path / "shots-received").exists()
    assert not (shots_dir / "shots.json").exists()

    space_dir = tmp_path / "excel_gpt_uploads" / "n_excel_gpt_pk_space_lf"
    space_dir.mkdir(parents=True)
    (space_dir / "space_frames.json").write_text("{}", encoding="utf-8")
    (tmp_path / "space-adaptive" / "digest").mkdir(parents=True)
    (tmp_path / "space-adaptive" / "digest" / "scene-1.json").write_text("{}", encoding="utf-8")
    removed_space = excel_gpt_node.wipe_node_result_outputs(project, "n_excel_gpt_pk_space_lf")
    assert "space_frames.json" in removed_space
    assert "space-adaptive" in removed_space
    assert not (tmp_path / "space-adaptive").exists()


def test_full_restart_clears_node_attrs_and_registries(monkeypatch, tmp_path):
    """Полный перезапуск чистит attrs своей ноды, не трогая чужие поля."""
    import asyncio

    from app.services import excel_gpt_node
    from app.services.plan_cinema import apply as plan_apply

    project = SimpleNamespace(
        id=97, data_dir=tmp_path, meta={}, item_descriptions=["Старый — описание"]
    )

    class FakeFrame:
        def __init__(self, attrs):
            self.attrs = attrs

    frames = [
        FakeFrame({"кадры": [{"id": "S1-K1"}], "речь": {"тип": "диалог"}, "логика_сцены": {"номер": 1}}),
    ]

    async def fake_load_scenes(session, proj):
        return frames

    calls: dict[str, int] = {}

    async def fake_archive_chars(session, proj, codes):
        calls["chars"] = len(codes)
        return 3

    async def fake_archive_items(session, proj, codes):
        calls["items"] = len(codes)
        return 2

    monkeypatch.setattr(plan_apply, "load_scenes", fake_load_scenes)
    monkeypatch.setattr(plan_apply, "archive_characters_not_in", fake_archive_chars)
    monkeypatch.setattr(plan_apply, "archive_items_not_in", fake_archive_items)
    import sqlalchemy.orm.attributes as sa_attrs

    monkeypatch.setattr(sa_attrs, "flag_modified", lambda *args, **kwargs: None)

    class FakeSession:
        flushed = 0

        async def flush(self):
            FakeSession.flushed += 1

    session = FakeSession()
    removed = asyncio.run(excel_gpt_node.wipe_node_outputs(session, project, "n_excel_gpt_pk_shots_lf"))
    assert "кадры" not in frames[0].attrs
    assert "речь" in frames[0].attrs and "логика_сцены" in frames[0].attrs
    assert any(item.startswith("attrs:") for item in removed)

    asyncio.run(excel_gpt_node.wipe_node_outputs(session, project, "n_excel_gpt_pk_cast_lf"))
    assert calls["chars"] == 0  # архив всех персонажей (keep пуст)
    asyncio.run(excel_gpt_node.wipe_node_outputs(session, project, "n_excel_gpt_pk_items_lf"))
    assert calls["items"] == 0
    assert project.item_descriptions == []
    assert FakeSession.flushed >= 3


def test_dialogues_progress_counts_only_llm_scenes(monkeypatch, tmp_path):
    """Диалоги: % растёт по сценам с LLM; сцена только с готовыми репликами не в total."""
    import asyncio
    import json as _json

    from app.services.node_progress import progress_path, track_node_progress

    scene_ready = {
        "номер": 1,
        "сцена": "СЦЕНА 1",
        "нужно": {"персонажи": [{"код": "c01", "имя": "Мадара"}]},
        "единицы": [
            {
                "порядок": 1,
                "тип": "реплика",
                "кто": "Мадара",
                "кто_код": "c01",
                "слова": {
                    "режим": "готово",
                    "кто": "c01",
                    "кому": "",
                    "текст": "Привет.",
                    "эмоция": "спокойно",
                },
            }
        ],
    }
    scene_llm = {
        "номер": 2,
        "сцена": "СЦЕНА 2",
        "нужно": {"персонажи": [{"код": "c01", "имя": "Мадара"}]},
        "единицы": [
            {
                "порядок": 1,
                "тип": "реплика",
                "кто": "Мадара",
                "кто_код": "c01",
                "слова": {
                    "режим": "готово",
                    "кто": "c01",
                    "кому": "",
                    "текст": "Вот и всё.",
                    "эмоция": "",
                },
            }
        ],
    }
    artifact = {"версия": "intake-1", "сцены": {"1": scene_ready, "2": scene_llm}}
    project = SimpleNamespace(id=96, data_dir=tmp_path, meta={}, title="тест")
    asked: list[str] = []

    async def fake_ask_json(proj, node_key, prompt, accompanying):
        asked.append(prompt)
        return {"реплики": [{"порядок": 1, "эмоция": "устало"}]}

    monkeypatch.setattr(nodes, "_ask_json", fake_ask_json)
    monkeypatch.setattr(
        nodes, "_read_master", lambda *a, **k: "СЦЕНА={{СЦЕНА}}|ПЕРСОНАЖИ={{ПЕРСОНАЖИ}}|РЕПЛИКИ={{РЕПЛИКИ}}"
    )

    class FakeFrame:
        number = 0

        def __init__(self, number):
            self.number = number
            self.uuid = f"uuid-{number}"

    class FakeApply:
        async def load_scenes(self, session, proj):
            return [FakeFrame(1), FakeFrame(2)]

        def read_artifact(self, proj, key, name):
            assert name == "scene_logic.json"
            return artifact

        async def write_scene_attrs(self, session, proj, uuid, payload):
            return None

        def save_artifact(self, proj, node_key, name, payload):
            path = tmp_path / name
            path.write_text(_json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return path

    class FakeSession:
        async def commit(self):
            pass

    monkeypatch.setattr(nodes, "_apply", lambda: FakeApply())
    node_key = "n_excel_gpt_pk_dialogues_lf"
    with track_node_progress(project, node_key, scope=(8, "2026-12-21T20:00:00")):
        asyncio.run(nodes._run_dialogues_lf(FakeSession(), project, node_key=node_key))
    saved = _json.loads(progress_path(project, node_key).read_text(encoding="utf-8"))
    assert saved["batched"] is True
    assert saved["total"] == 1  # только сцена 2 требует LLM
    assert saved["done"] == 1.0
    assert len(asked) == 1 and "СЦЕНА 2" in asked[0]


def test_done_intake_with_artifact_is_not_marked_failed_by_reconcile(tmp_path):
    """Старый NodeRun Приёма не должен становиться failed, если scene_logic.json готов.

    P12 20:48: после рестарта бэкенда добитый NodeRun intake стал failed
    («нода 1 упала») при живом артефакте. Теперь reconcile лечит такую ноду
    в done, а после full wipe (файла нет) — честно оставляет failed.
    """
    from types import SimpleNamespace

    from app.models import ProjectStatus as _ProjectStatus
    from app.services.run_sync import _node_already_succeeded_for_project

    artifact = tmp_path / "scene_logic.json"
    artifact.write_text("{}", encoding="utf-8")
    project = SimpleNamespace(
        status=_ProjectStatus.enrich_1_ready,
        meta={
            "excel_gpt_nodes": {
                "n_excel_gpt_pk_intake": {
                    "gateStatus": "pass",
                    "lastReplyPath": str(artifact),
                }
            }
        },
    )
    nr = SimpleNamespace(node_type="excel_gpt", node_key="n_excel_gpt_pk_intake")
    assert _node_already_succeeded_for_project(project, nr) is True
    artifact.unlink()
    assert _node_already_succeeded_for_project(project, nr) is False


def test_start_group_is_loaded_with_expected_prompts():
    groups = node_groups.all_groups()
    assert "scenario_intake_start" in groups
    loaded = groups["scenario_intake_start"]
    by_key = {node.local_key: node for node in loaded.nodes}
    assert by_key["n_excel_gpt_pk_intake"].prompt_variant == "logic_intake_v1"
    assert by_key["n_excel_gpt_pk_dialogues_lf"].prompt_variant == "dialogues_lf"
    assert by_key["n_excel_gpt_pk_cast_lf"].prompt_variant == "cast_lf"
    assert by_key["n_excel_gpt_pk_items_lf"].prompt_variant == "items_lf"
    assert by_key["n_excel_gpt_pk_locations_lf"].prompt_variant == "locations_passport_ru"
    assert by_key["n_excel_gpt_pk_space_lf"].prompt_variant == "space_frames_plan_ru"
    assert by_key["n_excel_gpt_pk_shots_lf"].prompt_variant == "scenes_to_frames_plan_units_ru"
    assert by_key["n_excel_gpt_pk_audit_lf"].prompt_variant is None
    assert by_key["n_topic_0_scenario"].node_type == "topic"


def test_new_nodes_are_registered():
    assert nodes.is_plan_cinema_node("n_excel_gpt_pk_intake") is True
    assert nodes.is_plan_cinema_node("n_excel_gpt_pk_dialogues_lf") is True
    assert nodes.plan_cinema_node_kind("n_excel_gpt_pk_intake") == "intake"
    assert nodes.plan_cinema_node_kind("n_excel_gpt_pk_dialogues_lf") == "dialogues_lf"
    assert nodes._HANDLERS["intake"] is nodes._run_intake
    assert nodes._HANDLERS["dialogues_lf"] is nodes._run_dialogues_lf
    for key, kind in (
        ("n_excel_gpt_pk_cast_lf", "cast_lf"),
        ("n_excel_gpt_pk_items_lf", "items_lf"),
        ("n_excel_gpt_pk_locations_lf", "locations_lf"),
        ("n_excel_gpt_pk_space_lf", "space_lf"),
        ("n_excel_gpt_pk_shots_lf", "shots_lf"),
        ("n_excel_gpt_pk_audit_lf", "audit_lf"),
    ):
        assert nodes.is_plan_cinema_node(key) is True
        assert nodes.plan_cinema_node_kind(key) == kind
        assert kind in nodes._HANDLERS
    assert nodes._HANDLERS["cast_lf"] is nodes._run_cast_lf
    assert nodes._HANDLERS["items_lf"] is nodes._run_items_lf
    assert nodes._HANDLERS["locations_lf"] is nodes._run_locations
    assert nodes._HANDLERS["space_lf"] is nodes._run_space
    assert nodes._HANDLERS["shots_lf"] is nodes._run_shots
    assert nodes._HANDLERS["audit_lf"] is nodes._run_audit
    assert nodes._HANDLERS["logic_audit"] is nodes._run_logic_audit


def test_new_prompt_files_exist_and_have_inputs():
    intake = (PROMPT_DIR / "logic_intake_v1.md").read_text(encoding="utf-8")
    dialogues = (PROMPT_DIR / "dialogues_lf.md").read_text(encoding="utf-8")
    assert "{{СЦЕНАРИЙ}}" in intake
    assert "{{МЕТА}}" in intake
    assert "{{КОНТЕКСТ}}" in intake
    assert "{{БАТЧ}}" in intake
    assert "только JSON" in intake
    assert "Кадр" in intake and "не объединяй" in intake
    cast = (PROMPT_DIR / "cast_lf.md").read_text(encoding="utf-8")
    assert "{{ПЕРСОНАЖИ}}" in cast and "{{СЦЕНАРИЙ}}" in cast
    assert "только JSON" in cast
    items = (PROMPT_DIR / "items_lf.md").read_text(encoding="utf-8")
    assert "{{ПРЕДМЕТЫ}}" in items and "{{СЦЕНАРИЙ}}" in items
    assert "только JSON" in items
    # Три правила отбора (запрос пользователя 21.12.2026) + аниме-сериал.
    assert "Часть локации / архитектура / среда / транспорт" in items
    assert "Часть персонажа / экипировка / способность" in items
    assert "в нескольких кадрах" in items
    assert "Не включай отклонённое" in items
    # Логика: дочерние через родителя, без клонов; локации — один корень.
    assert "родитель" in intake and "что_изменилось" in intake
    assert "дочерний" in intake and "клон" in intake
    assert "одна корневая локация" in intake.lower() or "одно физическое место" in intake.lower()
    assert "{{СЦЕНА}}" in dialogues
    assert "{{ПЕРСОНАЖИ}}" in dialogues
    assert "{{РЕПЛИКИ}}" in dialogues
    assert "не меняй" in dialogues


def test_items_lf_honours_model_skip_and_excludes_from_cards(monkeypatch, tmp_path):
    """Модель отсеяла часть локации/персонажа → они не попадают в Entity(prop)."""
    import asyncio
    import json as _json

    source_scene = {
        "номер": 1,
        "сцена": "СЦЕНА 1. БОЙ\nМеч в руке. Колонна рядом. Доспех на Мадаре.",
        "единицы": [
            {"порядок": 1, "тип": "действие", "кто": "Мадара", "что_делает": "держит меч"}
        ],
        "нужно": {
            "персонажи": [{"код": "c01", "имя": "Мадара", "режим": "готово"}],
            "предметы": [
                {"код": "p01", "название": "Меч", "режим": "готово",
                 "готово": {"положение": "Меч в правой руке."}, "сцены": [1]},
                {"код": "p02", "название": "Колонна портика", "режим": "частично",
                 "готово": {"положение": "Колонна восточнее центра."}, "задача": "описание", "сцены": [1]},
                {"код": "p03", "название": "Доспех Мадары", "режим": "готово",
                 "готово": {"описание": "Красный пластинчатый доспех."}, "сцены": [1]},
                {"код": "p04", "название": "p01", "режим": "частично", "сцены": [1]},
            ],
            "места": [],
        },
        "задачи": [],
    }
    artifact = {
        "версия": "intake-1",
        "сцены": {"1": source_scene},
        "покрытие": {"сцен": 1, "единиц": 1, "битов": 1, "реплик_готово": 0, "реплик_задача": 0},
    }
    project = SimpleNamespace(
        id=98, topic="Меч в руке. Колонна рядом. Доспех на Мадаре.",
        title="тест", meta={}, data_dir=tmp_path, item_descriptions=[],
    )
    captured: dict = {}

    async def fake_ask_json(proj, node_key, prompt, accompanying):
        captured["prompt"] = prompt
        return {
            "предметы": [
                {"код": "p01", "название": "Меч", "описание": "Меч в правой руке; стальной клинок.", "выведено": ["материал"]}
            ],
            "пропустить": [
                {"код": "p02", "название": "Колонна портика", "почему": "часть локации"},
                {"код": "p03", "название": "Доспех Мадары", "почему": "часть персонажа"},
            ],
        }

    class FakeApply:
        def read_artifact(self, proj, key, name):
            assert name == "scene_logic.json"
            return artifact

        async def upsert_items(self, session, proj, items):
            captured["cards"] = items
            proj.item_descriptions = [f"{i['название']} — {i['описание']}" for i in items]
            return len(items)

        def save_artifact(self, proj, node_key, name, payload):
            captured["artifact"] = payload
            path = tmp_path / name
            path.write_text(_json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return path

    class FakeSession:
        async def commit(self):
            pass

    monkeypatch.setattr(nodes, "_ask_json", fake_ask_json)
    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "ПРЕДМЕТЫ={{ПРЕДМЕТЫ}}|СЦЕНАРИЙ={{СЦЕНАРИЙ}}")
    monkeypatch.setattr(nodes, "_apply", lambda: FakeApply())
    result = asyncio.run(nodes._run_items_lf(FakeSession(), project, node_key="n_excel_gpt_pk_items_lf"))
    assert [card["название"] for card in captured["cards"]] == ["Меч"]
    assert "Меч в правой руке." in captured["cards"][0]["описание"]
    assert "ПРЕДМЕТЫ=" in captured["prompt"]
    assert '"p02"' in captured["prompt"] and "Колонна портика" in captured["prompt"]
    assert '"p01"' in captured["prompt"] and '"p03"' in captured["prompt"]
    skipped = captured["artifact"]["пропущено"]
    reasons = {row["код"]: row["почему"] for row in skipped}
    assert reasons["p02"] == "часть локации"
    assert reasons["p03"] == "часть персонажа"
    assert "p04" in reasons
    assert all(row["название"] != "Меч" for row in skipped)
    assert "Предметы: записано 1" in result.reply_text
    assert project.item_descriptions[0].startswith("Меч — Меч в правой руке; стальной клинок.")
    assert "Меч в правой руке." in project.item_descriptions[0]


def test_run_intake_empty_topic_raises_before_llm():
    project = SimpleNamespace(id=99, topic="", title="тест", meta={}, data_dir=Path("."))
    with pytest.raises(RuntimeError, match="сценарий пуст"):
        asyncio.run(nodes._run_intake(None, project, node_key="n_excel_gpt_pk_intake"))


def test_canvas_kind_node_prefers_upstream():
    project = SimpleNamespace(
        meta={
            "canvas_graph": {
                "nodes": [
                    {"id": "n_topic_0_scenario", "type": "topic"},
                    {"id": "n_excel_gpt_pk_intake", "type": "excel_gpt"},
                    {"id": "n_excel_gpt_pk_dialogues_lf", "type": "excel_gpt"},
                ],
                "edges": [
                    {"source": "n_topic_0_scenario", "target": "n_excel_gpt_pk_intake"},
                    {"source": "n_excel_gpt_pk_intake", "target": "n_excel_gpt_pk_dialogues_lf"},
                ],
            }
        }
    )
    assert (
        nodes._canvas_kind_node(project, "intake", upstream_of="n_excel_gpt_pk_dialogues_lf")
        == "n_excel_gpt_pk_intake"
    )
    assert nodes._canvas_kind_node(project, "intake") == "n_excel_gpt_pk_intake"
