from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.plan_cinema import nodes
from app.services.plan_cinema import space_frames as sf

CHARACTERS = [
    {"id": "c01", "имя": "Иван"},
    {"id": "c02", "имя": "Пётр"},
]
ITEMS = [{"код": "p01", "название": "письмо"}]


def test_prompt_file_exists_and_has_all_inputs() -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / "templates" / "node_groups" / "plan_cinema" / "space_frames_plan_ru.md"
    )
    text = path.read_text(encoding="utf-8")
    for placeholder in ("СЦЕНА", "ЛОКАЦИЯ", "ПЕРСОНАЖИ", "ПРЕДМЕТЫ", "КАДРЫ"):
        assert "{{" + placeholder + "}}" in text


def _old_logic() -> dict:
    return {
        "сцены": [
            {
                "номер": 1,
                "начальное_состояние": [
                    {
                        "код": "c01",
                        "имя": "Иван",
                        "место": "у стола",
                        "поза": "стоит",
                        "взгляд": "на письмо",
                        "держит": [],
                        "виден": True,
                    },
                    {
                        "код": "c02",
                        "имя": "Пётр",
                        "место": "у окна",
                        "поза": "сидит",
                        "взгляд": "на стол",
                        "держит": [],
                        "виден": True,
                    },
                ],
                "единицы": [
                    {
                        "порядок": 1,
                        "кто": "Иван",
                        "кто_код": "c01",
                        "что_делает": "берёт письмо со стола",
                        "до": {
                            "место": "у стола",
                            "поза": "стоит, руки опущены",
                            "взгляд": "на письмо",
                            "держит": [],
                            "виден": True,
                        },
                        "после": {
                            "место": "у стола",
                            "поза": "стоит, правая рука на письме",
                            "взгляд": "на письмо",
                            "держит": ["письмо"],
                            "виден": True,
                        },
                    },
                    {
                        "порядок": 2,
                        "кто": "Иван",
                        "кто_код": "c01",
                        "что_делает": "поднимает письмо",
                        "до": {
                            "место": "у стола",
                            "поза": "стоит, правая рука на письме",
                            "взгляд": "на письмо",
                            "держит": ["письмо"],
                            "виден": True,
                        },
                        "после": {
                            "место": "у стола",
                            "поза": "стоит, письмо поднято",
                            "взгляд": "на письмо",
                            "держит": ["письмо"],
                            "виден": True,
                        },
                    },
                ],
            }
        ]
    }


def test_old_logic_builds_one_frame_per_link_with_all_people() -> None:
    frames = sf.frames_from_logic(_old_logic(), scene_number=2, characters=CHARACTERS, items=ITEMS)
    assert [frame["id"] for frame in frames] == ["S2-L1", "S2-L2"]
    assert all(frame["логика_порядок"] in (1, 2) for frame in frames)

    first = frames[0]
    assert [char["код"] for char in first["до"]["персонажи"]] == ["c01", "c02"]
    assert [char["код"] for char in first["после"]["персонажи"]] == ["c01", "c02"]
    assert first["до"]["персонажи"][0]["поза"] == "стоит, руки опущены"
    assert first["после"]["персонажи"][0]["держит"] == ["p01"]

    # Второй кадр стартует с состояния после первого.
    second_before = {char["код"]: char for char in frames[1]["до"]["персонажи"]}
    first_after = {char["код"]: char for char in frames[0]["после"]["персонажи"]}
    assert second_before["c01"]["поза"] == first_after["c01"]["поза"]
    assert second_before["c02"] == first_after["c02"]


def test_item_has_location_and_owner_after_pickup() -> None:
    frames = sf.frames_from_logic(_old_logic(), scene_number=1, characters=CHARACTERS, items=ITEMS)
    first = frames[0]
    before = {item["код"]: item for item in first["до"]["предметы"]}
    after = {item["код"]: item for item in first["после"]["предметы"]}
    assert before["p01"]["у_кого"] in (None, "")
    assert after["p01"]["у_кого"] == "c01"
    assert after["p01"]["где"].startswith("в руках ")


def test_new_timeline_derives_before_inside_scene_without_previous_scene() -> None:
    logic = {
        "начальное_состояние": [
            {
                "код": "c01",
                "имя": "Иван",
                "место": "у стола",
                "поза": "стоит",
                "взгляд": "на дверь",
                "держит": [],
            }
        ],
        "таймлайн": [
            {
                "порядок": 1,
                "код": "c01",
                "что_делает": "идёт к двери",
                "место_после": "у двери",
                "поза_после": "стоит у двери",
                "держит_после": [],
                "взгляд": "на дверь",
            },
            {
                "порядок": 2,
                "код": "c02",
                "что_делает": "входит",
                "вход": "через дверь",
                "место_после": "на пороге",
                "поза_после": "стоит на пороге",
                "держит_после": [],
                "взгляд": "на Ивана",
            },
        ],
        "сцены": [],
    }
    frames = sf.frames_from_logic(
        logic, scene_number=4, characters=CHARACTERS, items=[]
    )
    assert len(frames) == 2
    # Второй кадр не наследует кадр из другой сцены/другого звена как вход:
    # у входящего Петра есть только после, в до его ещё нет.
    assert [char["код"] for char in frames[0]["до"]["персонажи"]] == ["c01"]
    assert [char["код"] for char in frames[0]["после"]["персонажи"]] == ["c01"]
    assert [char["код"] for char in frames[1]["до"]["персонажи"]] == ["c01"]
    assert [char["код"] for char in frames[1]["после"]["персонажи"]] == ["c01", "c02"]
    assert frames[1]["до"]["персонажи"][0]["где"] == "у двери"


def test_new_logic_item_owner_code_is_kept_as_code() -> None:
    logic = {
        "начальное_состояние": [
            {"код": "c01", "имя": "Иван", "место": "у стола", "поза": "стоит", "держит": ["письмо"]}
        ],
        "предметы": [{"id": "письмо", "у_кого": "c01", "что_происходит": "лежит в руках"}],
        "таймлайн": [
            {
                "порядок": 1,
                "код": "c01",
                "что_делает": "читает письмо",
                "место_после": "у стола",
                "поза_после": "стоит, читает",
                "держит_после": ["письмо"],
                "взгляд": "на письмо",
            }
        ],
        "сцены": [],
    }
    frames = sf.frames_from_logic(logic, scene_number=5, characters=CHARACTERS, items=ITEMS)
    item = frames[0]["до"]["предметы"][0]
    assert item["у_кого"] == "c01"
    assert frames[0]["до"]["персонажи"][0]["держит"] == ["p01"]


def test_item_actor_updates_full_item_entity() -> None:
    logic = _old_logic()
    units = logic["сцены"][0]["единицы"]
    units.append({
        "порядок": 3,
        "кто": "письмо",
        "кто_код": "p01",
        "что_делает": "письмо лежит на столе",
        "до": {"где": "в руках Ивана", "состояние": "поднято", "у_кого": "Иван"},
        "после": {"где": "на столе у окна", "состояние": "лежит", "у_кого": None},
    })
    frames = sf.frames_from_logic(logic, scene_number=1, characters=CHARACTERS, items=ITEMS)
    after = {item["код"]: item for item in frames[-1]["после"]["предметы"]}["p01"]
    assert after["где"] == "на столе у окна"
    assert after["состояние"] == "лежит"
    assert after["у_кого"] is None


def test_item_registry_is_shared_between_scenes_and_keeps_logic_codes() -> None:
    scenes = [{"предметы": ["письмо"]}, {"предметы": []}]
    logics = [
        {"нужно": {"предметы": [{"название": "письмо", "код": "p01"}]}},
        {"начальное_состояние": [{"код": "c01", "имя": "Иван", "держит": ["ключ"]}]},
    ]
    registry = sf.build_item_registry([], scenes, logics)
    names = {item["название"]: item["код"] for item in registry}
    assert names["письмо"] == "p01"
    assert names["ключ"] == "p02"
    assert [entry for entry in sf.items_for_scene(["письмо"], logics[0], registry)] == [
        {"код": "p01", "название": "письмо"}
    ]


def _payload_for(frames: list[dict]) -> dict:
    payload = {"кадры": []}
    for frame in frames:
        item = {"id": frame["id"]}
        for side in ("до", "после"):
            item[side] = {
                "персонажи": [
                    {
                        "код": char["код"],
                        "имя": char["имя"],
                        "где": "подробное место",
                        "поза": (
                            "подробная поза; руки опущены вдоль тела"
                            if "руки опущены" in (char.get("поза") or "")
                            else "подробная поза"
                        ),
                        "корпус": "корпус к столу",
                        "взгляд": "на стол",
                        "руки": (
                            "Руки опущены вдоль тела."
                            if "руки опущены" in (char.get("поза") or "")
                            else "правая рука на столе"
                        ),
                    }
                    for char in frame[side]["персонажи"]
                ],
                "предметы": [
                    {"код": entry["код"], "где": "на столе", "состояние": "лежит"}
                    for entry in frame[side]["предметы"]
                ],
            }
        payload["кадры"].append(item)
    return payload


def test_validate_and_merge_keeps_logic_identity_and_details() -> None:
    frames = sf.frames_from_logic(_old_logic(), scene_number=1, characters=CHARACTERS, items=ITEMS)
    payload = _payload_for(frames)
    # Модель не имеет права менять владение и имена: эти поля берутся из каркаса.
    payload["кадры"][0]["до"]["персонажи"][0]["держит"] = ["подмена"]
    payload["кадры"][0]["до"]["персонажи"][0]["имя"] = "Чужое имя"
    merged, problems = sf.validate_and_merge(payload, frames)
    assert problems == []
    first = merged[0]["до"]["персонажи"][0]
    assert first["имя"] == "Иван"
    assert first["держит"] == []
    assert first["где"] == "подробное место"
    assert first["корпус"] == "корпус к столу"
    assert merged[0]["до"]["персонажи"][0]["виден"] is True


def test_validate_rejects_missing_entity_and_empty_detail() -> None:
    frames = sf.frames_from_logic(_old_logic(), scene_number=1, characters=CHARACTERS, items=ITEMS)
    payload = _payload_for(frames)
    payload["кадры"][0]["до"]["персонажи"].pop()
    payload["кадры"][1]["после"]["предметы"][0]["где"] = ""
    _, problems = sf.validate_and_merge(payload, frames)
    assert any("c02" in problem for problem in problems)
    assert any("p01" in problem and "где" in problem for problem in problems)


def test_non_coded_character_matches_by_name() -> None:
    frames = sf.frames_from_logic(_old_logic(), scene_number=1, characters=CHARACTERS, items=ITEMS)
    payload = _payload_for(frames)
    payload["кадры"][0]["до"]["персонажи"].append({
        "код": "",
        "имя": "Толпа",
        "где": "у входа",
        "поза": "стоит плотно",
        "корпус": "к трибуне",
        "взгляд": "на трибуну",
        "руки": "опущены",
    })
    base = deepcopy(frames[0])
    base["до"]["персонажи"].append({
        "код": "", "имя": "Толпа", "где": "у входа", "поза": "стоит",
        "взгляд": "на трибуну", "держит": [], "виден": True, "занятие": "",
    })
    # Проверка идентичности по имени действует только для бескодовых записей.
    merged, problems = sf.validate_and_merge(payload, [base] + frames[1:])
    assert problems == []
    assert merged[0]["до"]["персонажи"][-1]["имя"] == "Толпа"


def test_item_registry_merges_short_alias_without_second_code() -> None:
    project = [{"название": "клинок — тёмный, с болезненным узором", "код": "p04"}]
    scenes = [{"предметы": [{"название": "клинок", "код": "p04"}]}]
    logics = [{"нужно": {"предметы": [{"название": "клинок", "код": "p04"}]}}]
    registry = sf.build_item_registry(project, scenes, logics)
    assert registry == [{"код": "p04", "название": "клинок"}]


def test_item_actor_release_removes_holding() -> None:
    logic = _old_logic()
    units = logic["сцены"][0]["единицы"]
    units.append({
        "порядок": 3,
        "кто": "письмо",
        "кто_код": "p01",
        "что_делает": "письмо лежит на столе",
        "до": {"где": "в руках Ивана", "состояние": "поднято", "у_кого": "Иван"},
        "после": {"где": "на столе у окна", "состояние": "лежит", "у_кого": None},
    })
    frames = sf.frames_from_logic(logic, scene_number=1, characters=CHARACTERS, items=ITEMS)
    after_chars = {char["код"]: char for char in frames[-1]["после"]["персонажи"]}
    after_item = {item["код"]: item for item in frames[-1]["после"]["предметы"]}["p01"]
    assert after_chars["c01"]["держит"] == []
    assert after_item["у_кого"] is None
    assert after_item["где"] == "на столе у окна"


def test_variant_replaces_base_character_in_after_only() -> None:
    characters = [
        {"id": "c01", "имя": "Лоргар"},
        {"id": "c04", "имя": "Лоргар — пепельная кожа (вариация c01)", "правила": "c01"},
    ]
    logic = {
        "сцены": [{
            "номер": 1,
            "начальное_состояние": [{
                "код": "c01", "имя": "Лоргар", "место": "у крюка",
                "поза": "стоит", "держит": [], "виден": True,
            }],
            "единицы": [{
                "порядок": 1,
                "кто": "Лоргар — пепельная кожа (вариация c01)",
                "кто_код": "c04",
                "что_делает": "надевает рубище",
                "до": {"место": "у крюка", "поза": "стоит", "держит": [], "виден": True},
                "после": {"место": "у крюка", "поза": "стоит в рубище", "держит": [], "виден": True},
            }],
        }]
    }
    frames = sf.frames_from_logic(logic, scene_number=1, characters=characters, items=[])
    assert [c["код"] for c in frames[0]["до"]["персонажи"]] == ["c01"]
    assert [c["код"] for c in frames[0]["после"]["персонажи"]] == ["c04"]


def test_initial_item_state_does_not_take_future_action() -> None:
    logic = {
        "нужно": {"предметы": [{
            "название": "бомбы", "код": "p09",
            "у_кого_в_начале": "в небе над городом",
            "что_с_ним_делают": "падают на улицу и раскалываются",
        }]},
        "сцены": [{
            "номер": 1,
            "начальное_состояние": [],
            "единицы": [{
                "порядок": 1, "кто": None, "что_делает": "Над городом.",
                "до": None, "после": None,
            }],
        }],
    }
    frames = sf.frames_from_logic(
        logic, scene_number=1, characters=[], items=[{"код": "p09", "название": "бомбы"}]
    )
    item = frames[0]["до"]["предметы"][0]
    assert item["где"] == "в небе над городом"
    assert item["состояние"] == ""


def test_initial_item_in_character_list_goes_to_items() -> None:
    logic = {
        "сцены": [{
            "номер": 1,
            "начальное_состояние": [
                {"код": "c20", "имя": "Гарро", "место": "у терминала",
                 "поза": "стоит", "держит": [], "виден": True},
                {"код": "p08", "имя": "терминал связи", "место": "у стены",
                 "занятие": "включён", "виден": True},
            ],
            "единицы": [{
                "порядок": 1, "кто": None, "что_делает": "Гарро у терминала.",
                "до": None, "после": None,
            }],
        }]
    }
    frames = sf.frames_from_logic(
        logic, scene_number=1,
        characters=[{"id": "c20", "имя": "Гарро"}],
        items=[{"код": "p08", "название": "терминал связи"}],
    )
    chars = {c["код"] for c in frames[0]["до"]["персонажи"]}
    item = {i["код"]: i for i in frames[0]["до"]["предметы"]}["p08"]
    assert "p08" not in chars
    assert item["где"] == "у стены"
    assert item["состояние"] == "включён"


def test_validate_rejects_action_result_in_before() -> None:
    frames = sf.frames_from_logic(_old_logic(), scene_number=1, characters=CHARACTERS, items=ITEMS)
    payload = _payload_for(frames)
    payload["кадры"][0]["до"]["персонажи"][0]["поза"] = (
        "стоит у стола; правая ладонь лежит на бронзовом ободе"
    )
    payload["кадры"][0]["до"]["персонажи"][0]["руки"] = (
        "правая ладонь лежит на бронзовом ободе; левая опущена"
    )
    _, problems = sf.validate_and_merge(payload, frames)
    assert any("обе руки опущены" in problem for problem in problems)


def test_activity_updates_when_item_changes_hands_or_character_leaves() -> None:
    characters = [
        {"id": "c06", "имя": "Лидер мятежников"},
        {"id": "c07", "имя": "Эреб"},
    ]
    logic = {
        "сцены": [{
            "номер": 1,
            "начальное_состояние": [
                {"код": "c06", "имя": "Лидер мятежников", "место": "у стола",
                 "поза": "стоит", "занятие": "изучает карты города",
                 "держит": [], "виден": True},
                {"код": "c07", "имя": "Эреб", "место": "у стола",
                 "поза": "стоит", "занятие": "стоит в тени с клинком",
                 "держит": ["p04"], "виден": True},
            ],
            "единицы": [
                {
                    "порядок": 1, "кто": "Эреб", "кто_код": "c07",
                    "что_делает": "Кладёт клинок на подкладку.",
                    "до": {"место": "у стола", "поза": "стоит", "держит": ["p04"], "виден": True},
                    "после": {"место": "у стола", "поза": "стоит", "держит": [], "виден": True},
                },
                {
                    "порядок": 2, "кто": "Лидер мятежников", "кто_код": "c06",
                    "что_делает": "Берёт клинок с подкладки.",
                    "до": {"место": "у стола", "поза": "стоит", "держит": [], "виден": True},
                    "после": {"место": "у стола", "поза": "стоит", "держит": ["p04"], "виден": True},
                },
            ],
        }]
    }
    frames = sf.frames_from_logic(
        logic, scene_number=1, characters=characters,
        items=[{"код": "p04", "название": "клинок"}],
    )
    c07_after = next(c for c in frames[0]["после"]["персонажи"] if c["код"] == "c07")
    c06_after = next(c for c in frames[1]["после"]["персонажи"] if c["код"] == "c06")
    assert c07_after["занятие"] == "стоит в тени"
    assert "берёт клинок" in c06_after["занятие"].casefold()


def test_off_frame_item_is_not_visible_until_owner_appears() -> None:
    characters = [
        {"id": "c06", "имя": "Лидер мятежников"},
        {"id": "c08", "имя": "Хорус"},
    ]
    logic = {
        "нужно": {"предметы": [{
            "название": "клинок", "код": "p04",
            "у_кого_в_начале": "Лидер мятежников",
        }]},
        "сцены": [{
            "номер": 1,
            "начальное_состояние": [
                {"код": "c08", "имя": "Хорус", "место": "на улице",
                 "поза": "стоит", "держит": [], "виден": True},
            ],
            "единицы": [
                {
                    "порядок": 1, "кто": "Хорус", "кто_код": "c08",
                    "что_делает": "Прорывается вперёд.",
                    "до": {"место": "на улице", "поза": "стоит", "держит": [], "виден": True},
                    "после": {"место": "в проезде", "поза": "идёт", "держит": [], "виден": True},
                },
                {
                    "порядок": 2, "кто": "Лидер мятежников", "кто_код": "c06",
                    "что_делает": "Берёт клинок.",
                    "до": {"место": "в проезде", "поза": "стоит", "держит": [], "виден": True},
                    "после": {"место": "в проезде", "поза": "стоит", "держит": ["p04"], "виден": True},
                },
            ],
        }],
    }
    frames = sf.frames_from_logic(
        logic, scene_number=1, characters=characters,
        items=[{"код": "p04", "название": "клинок"}],
    )
    assert frames[0]["до"]["предметы"][0]["виден"] is False
    assert frames[1]["после"]["предметы"][0]["виден"] is True


@pytest.mark.asyncio
async def test_long_scene_is_split_into_batches(monkeypatch, tmp_path) -> None:
    base = [
        {
            "id": f"S1-L{index}",
            "логика_порядок": index,
            "действие": "действие",
            "до": {"персонажи": [], "предметы": []},
            "после": {"персонажи": [], "предметы": []},
        }
        for index in range(1, 6)
    ]
    job = {
        "number": 1,
        "scene_info": {"номер": 1, "место": "зал"},
        "location": {"код": "loc", "паспорт": {"description": "зал"}},
        "characters": [],
        "items": [],
        "base": base,
    }
    project = SimpleNamespace(id=7, data_dir=str(tmp_path), meta={})
    calls: list[int] = []

    async def fake_generate(_project, _node_key, _master, _job, *, batch=None):
        calls.append(len(batch or []))
        if len(batch or []) > 2:
            raise RuntimeError("ответ слишком длинный")
        return list(batch or [])

    monkeypatch.setattr(nodes, "node_llm_choice", lambda *_args: "test-model")
    monkeypatch.setattr(sf, "_generate_scene", fake_generate)
    frames = await sf._generate_scene_batched(
        project, "n_excel_gpt_pk_space", "промт", job
    )
    assert [frame["id"] for frame in frames] == [frame["id"] for frame in base]
    assert calls[0] == 4, "первая попытка должна быть общей пачкой, затем делиться"
    assert max(calls[1:]) <= 2
    assert any((tmp_path / "space-adaptive").rglob("*.json"))


@pytest.mark.asyncio
async def test_run_node_writes_only_its_own_scene_attr(monkeypatch, tmp_path) -> None:
    logic = _old_logic()
    frame = SimpleNamespace(
        uuid="scene-1-uuid", number=1,
        attrs={"логика_сцены": logic, "предметы": [], "персонажи": ["c01", "c02"],
               "сцена": "", "место": "у стола", "событие": "", "id_плана": []},
    )
    project = SimpleNamespace(id=7, data_dir=str(tmp_path), item_descriptions=[])
    (tmp_path / "spatial-layout-v1.json").write_text(
        json.dumps({"plan": {
            "locations": {"loc": {"id": "loc", "description": "Комната: стол у стены."}},
            "scenes": {"1": {"location_id": "loc", "initial_state": {}}},
        }}),
        encoding="utf-8",
    )
    writes: list[tuple[str, dict]] = []

    async def load_scenes(_session, _project):
        return [frame]

    async def load_characters(_session, _project):
        return {"c01": {"id": "c01", "имя": "Иван"}, "c02": {"id": "c02", "имя": "Пётр"}}

    async def write_scene_attrs(_session, _project, scene_uuid, patch):
        writes.append((scene_uuid, dict(patch)))

    fake_apply = SimpleNamespace(
        load_scenes=load_scenes,
        load_characters=load_characters,
        write_scene_attrs=write_scene_attrs,
        save_artifact=lambda _project, _node_key, _name, payload: tmp_path / "space_frames.json",
    )

    async def fake_batches(items, worker, commit, **_kwargs):
        for item in items:
            await commit(await worker(item))
        return []

    async def fake_generate(_project, _node_key, _master, job):
        return job["base"]

    monkeypatch.setattr(sf, "_generate_scene_batched", fake_generate)

    monkeypatch.setattr(nodes, "_apply", lambda: fake_apply)
    monkeypatch.setattr(nodes, "_scene_dict", lambda _frame: {
        "id": "scene-1-uuid", "номер": 1, "место": "у стола",
        "предметы": [], "событие": "", "сцена": "", "id_плана": [],
    })
    monkeypatch.setattr(nodes, "_registry_list", lambda chars: list(chars.values()))
    monkeypatch.setattr(nodes, "_read_master", lambda *_args: "Промт {{КАДРЫ}}")
    monkeypatch.setattr(nodes, "_run_in_batches", fake_batches)
    monkeypatch.setattr(nodes, "_parallel_limits", lambda _project: (1, 0.0))

    session = AsyncMock()
    result = await sf.run_space_frames(session, project, node_key="n_excel_gpt_pk_space")
    assert "Пространство" in result.reply_text
    assert writes and writes[0][0] == "scene-1-uuid"
    assert set(writes[0][1]) == {"пространственные_кадры"}
    assert len(writes[0][1]["пространственные_кадры"]) == 2
    assert not any(key in writes[0][1] for key in ("кадры", "постановка_камеры", "логика_сцены"))
