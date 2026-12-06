"""Independent regressions for compact camera inputs; no real DB or LLM calls."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import camera_planning as camera
from app.services.plan_cinema import nodes
from app.services.plan_cinema.camera_context import (
    build_batch_prompt,
    compact_history,
    compact_json,
    scene_registry,
)


def _row(index: int, *, extended: bool = True) -> dict:
    view = {
        "положение": f"К западу от колонны {index}; стол остаётся на северо-востоке",
        "высота": "1,63 м; ниже верхнего края двери",
        "цель": f"c03, лицо {index}; дверь в глубине слева",
        "видимые_персонажи": [{"код": "c03", "видимость": "до пояса", "положение": "справа"}],
        "видимое_пространство": "Полка слева, стол справа, дверной проём в глубине",
    }
    result = {
        "shot_id": f"S1-K{index}",
        "крупность": "средний до пояса",
        "ракурс": {
            "горизонтальный": "спереди справа три четверти",
            "вертикальный": "на уровне объекта",
            "показ": "прямой обзор",
        },
        "камера_начало": view,
        "камера_конец": {**copy.deepcopy(view), "положение": f"Конечная точка {index}"},
        "движение": {"тип": "удержание позиции", "начало": "", "траектория": "", "окончание": ""},
    }
    if extended:
        result["движение"].update(задача="Показать существующее действие", темп="не применяется")
        result["переход_к_следующему"] = {
            "shot_id": f"S1-K{index + 1}",
            "тип": "непрерывный переход",
            "приём": "Поворот к двери",
            "обоснование": "Сохраняет исходную ось",
            "начало": f"Конечная точка {index}",
            "конец": "Точный конец стыка: восточная грань двери, c03 справа",
        }
    return result


def _history(text: str) -> dict:
    return json.loads(next(line for line in text.splitlines() if line.startswith('{"последняя_полная":')))


def _setups(history: dict) -> list[dict]:
    return [dict(zip(history["каталог"]["поля"], row, strict=True)) for row in history["каталог"]["строки"]]


@pytest.mark.parametrize("count", [0, 1, 4, 8, 24])
def test_history_preserves_every_setup_geometry_exactly_once_and_full_last_boundary(count):
    accepted = [_row(i) for i in range(1, count + 1)]
    before = copy.deepcopy(accepted)
    text = compact_history(accepted)
    history = _history(text)
    assert history["последняя_полная"] == accepted[-1:]
    expected_fields = ["shot_id", "крупность", "ракурс", "камера_начало"]
    assert history["каталог"]["поля"] == expected_fields
    restored = _setups(history)
    assert restored == [{key: row[key] for key in expected_fields} for row in accepted[:-1]]
    seen = [row["shot_id"] for row in restored + history["последняя_полная"]]
    assert seen == [row["shot_id"] for row in accepted]
    assert len(seen) == len(set(seen))
    if accepted:
        assert history["последняя_полная"][0]["переход_к_следующему"] == accepted[-1]["переход_к_следующему"]
        history["последняя_полная"][0]["камера_конец"]["положение"] = "Проверка независимости"
    if restored:
        restored[0]["камера_начало"]["видимые_персонажи"].clear()
    assert accepted == before


def test_history_keeps_identical_camera_geometry_for_distinct_shot_ids():
    accepted = [_row(i) for i in range(1, 6)]
    for row in accepted[1:]:
        row["камера_начало"] = copy.deepcopy(accepted[0]["камера_начало"])
    restored = _setups(_history(compact_history(accepted)))
    assert [row["shot_id"] for row in restored] == [f"S1-K{i}" for i in range(1, 5)]
    assert all(row["камера_начало"] == accepted[0]["камера_начало"] for row in restored)


def test_compact_json_is_only_whitespace_compaction():
    value = {
        "реплика": 'Строка\n«Привет», "c03"',
        "число": 1.25,
        "флаг": False,
        "нет": None,
        "вложено": ["юг", {"высота": "1,63 м"}],
    }
    before = copy.deepcopy(value)
    assert json.loads(compact_json(value)) == value
    assert value == before
    assert len(compact_json(value)) < len(json.dumps(value, ensure_ascii=False))


@pytest.mark.parametrize("extended", [False, True])
def test_batch_keeps_custom_base_and_target_order_without_mutation(extended):
    base = "СВОЙ ПРОМТ\n{" + '"поле":"Ничего не вырезать"}'
    targets = ["S1-K9", "S1-K10"]
    accepted = [_row(i, extended=extended) for i in range(1, 9)]
    before = copy.deepcopy((targets, accepted))
    prompt = build_batch_prompt(base, targets, accepted, extended)
    assert prompt.startswith(base + "\n\n")
    assigned = next(line for line in prompt.splitlines() if line.startswith("Назначенные shot_id: "))
    assert json.loads(assigned.split(": ", 1)[1]) == targets
    assert _history(prompt)["последняя_полная"] == accepted[-1:]
    assert (targets, accepted) == before
    if extended:
        assert "даже вне порции" in prompt
        assert "исходящий стык обязательны" in prompt
        assert "переход_к_следующему.конец" in prompt
        assert "при продолжении композиции" in prompt
    else:
        assert "Переход последнего назначенного" not in prompt
        assert "исходящий стык обязательны" not in prompt
        assert "переход_к_следующему" not in prompt


def test_registry_finds_codes_in_dialogue_nested_strings_and_preserves_order_and_records():
    registry = [
        {"id": "c04", "имя": "Вариант", "ref_ids": ["c01"], "всё": {"одежда": ["плащ"]}},
        {"id": "c02", "имя": "Говорящий"},
        {"id": "c01", "имя": "База"},
        {"id": "c03", "имя": "Лишний"},
    ]
    scene = {"персонажи": ["c04"]}
    shots = [{"реплики": [{"говорит": "C02", "текст": "Голос из-за двери"}]}]
    before = copy.deepcopy((scene, shots, registry))
    result = scene_registry(scene, shots, registry)
    assert result == registry[:3]
    result[0]["всё"]["одежда"].append("не должна попасть в оригинал")
    assert (scene, shots, registry) == before


@pytest.mark.parametrize(
    "field", ["ref_ids", "rules", "base", "base_id", "base_code", "variant_of", "parent_id"]
)
def test_registry_retains_transitive_base_variant_dependencies_and_cycles(field):
    registry = [
        {"id": "c03", field: ["c02"]},
        {"id": "c02", "rules": "База c01"},
        {"id": "c01", "ref_ids": ["c03"]},
        {"id": "c04"},
    ]
    assert scene_registry({"персонажи": ["c03"]}, [], registry) == registry[:3]


@pytest.mark.parametrize("dependency", [{"c01": True}, {"variants": {"c01": {"weight": 1}}}])
def test_registry_dependency_mapping_keys_are_not_silently_dropped(dependency):
    registry = [{"id": "c03", "ref_ids": dependency}, {"id": "c01"}, {"id": "c02"}]
    result = scene_registry({"персонажи": ["c03"]}, [], registry)
    assert {row["id"] for row in result} >= {"c03", "c01"}


@pytest.mark.parametrize(
    ("scene", "registry"),
    [
        ({"сцена": "Без кодов"}, [{"id": "c01"}, {"id": "c02"}]),
        ({"персонажи": ["c99"]}, [{"id": "c01"}, {"id": "c02"}]),
        ({"персонажи": ["c01"]}, [{"id": "c01", "base_id": "c99"}, {"id": "c02"}]),
        ({"персонажи": ["c01"]}, [{"id": "c01"}, {"id": "C01"}, {"id": "c02"}]),
        ({"персонажи": ["c01"]}, [{"id": "c01"}, {"id": "not-a-code"}]),
        ({"персонажи": ["c01"]}, [{"id": "c01"}, {"id": 2}]),
    ],
)
def test_registry_ambiguous_or_unknown_inputs_fail_safe_to_independent_full_copy(scene, registry):
    before = copy.deepcopy(registry)
    result = scene_registry(scene, [], registry)
    assert result == registry
    result[0]["mutated"] = True
    assert registry == before


def test_registry_code_matching_does_not_confuse_prefixes_or_embedded_identifiers():
    registry = [{"id": "c01"}, {"id": "c010"}, {"id": "c02"}]
    result = scene_registry({"сцена": "(C010), xc01 c01suffix _c01"}, [], registry)
    assert result == [registry[1]]


def test_master_keeps_physics_staging_lock_and_boundary_contract():
    master = (
        Path(__file__).resolve().parents[1] / "templates/node_groups/plan_cinema/camera_plan_ru.md"
    ).read_text(encoding="utf-8")
    for placeholder in ("{{СЦЕНА}}", "{{ШОТЫ}}", "{{ЛОКАЦИЯ}}", "{{РЕЕСТР}}"):
        assert master.count(placeholder) == 1
    assert "ТОЛЬКО назначенные shot_id" in master
    assert "не объединяй, не дели" in master
    assert "не переставляй людей ради композиции" in master
    assert "ВЫБОРОМ КАМЕРЫ, не перестановкой участников" in master
    assert "физическая расстановка остаётся прежней" in master
    assert "Камера и её путь не проходят сквозь стены, пол, перекрытия, мебель и людей" in master
    assert "каждый физический участок записывается один раз" in master
    assert "точная начальная камера следующего шота, включая крупность" in master
    assert "Следующая запись принимает её, даже на границе порций" in master
    assert "не похожий кадр и не следующая сцена" in master
    assert "null только в конце сцены" in master


def test_master_preserves_full_output_shape_and_closed_camera_values():
    master = (
        Path(__file__).resolve().parents[1] / "templates/node_groups/plan_cinema/camera_plan_ru.md"
    ).read_text(encoding="utf-8")
    example = json.loads(next(line for line in master.splitlines() if line.startswith('{"шоты":')))
    output = example["шоты"][0]
    expected = _row(1)
    assert set(output) == set(expected)
    for field in ("ракурс", "камера_начало", "камера_конец", "движение", "переход_к_следующему"):
        assert set(output[field]) == set(expected[field])
    assert set(output["камера_начало"]["видимые_персонажи"][0]) == {"код", "видимость", "положение"}
    for enum in (
        "дальний",
        "общий",
        "средний до колен",
        "средний до пояса",
        "средне-крупный",
        "крупный",
        "деталь",
        "спереди",
        "спереди слева три четверти",
        "спереди справа три четверти",
        "левый профиль",
        "правый профиль",
        "сзади слева три четверти",
        "сзади справа три четверти",
        "со спины",
        "не применяется",
        "на уровне объекта",
        "сверху под углом",
        "строго сверху",
        "снизу под углом",
        "прямой обзор",
        "через левое плечо",
        "через правое плечо",
        "от лица",
        "удержание позиции",
        "горизонтальная панорама",
        "вертикальная панорама",
        "наезд",
        "отъезд",
        "боковой проезд",
        "боковое сопровождение",
        "сопровождение перед персонажем",
        "сопровождение за персонажем",
        "подъём",
        "опускание",
        "обход",
        "продолжение композиции",
        "непрерывный переход",
        "склейка",
        "конец сцены",
    ):
        assert f"«{enum}»" in master


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    shots = [
        {
            "id": f"S1-K{i}",
            "действие": "c03 стоит",
            "кто_где": "c03 справа",
            "позы": "c03 стоит",
            "реплики": [{"говорит": "c03", "текст": "Да"}],
        }
        for i in range(1, 10)
    ]
    scene = {"id": "uuid-test", "номер": 1, "сцена": "Сцена с c03", "персонажи": ["c03"]}
    passport = {"id": "home", "description": "Дверь на севере"}
    frame = SimpleNamespace(attrs={"кадры": shots, "паспорт_локации": passport})
    characters = {
        "c03": {"id": "c03", "имя": "Актёр", "base_id": "c01"},
        "c01": {"id": "c01", "имя": "База"},
        "c02": {"id": "c02", "имя": "UNRELATED_DO_NOT_SEND"},
    }
    master = "# Агент: постановка камеры — camera-v2\n{{СЦЕНА}}\n{{ЛОКАЦИЯ}}\n{{ШОТЫ}}\n{{РЕЕСТР}}"
    apply = SimpleNamespace(
        load_scenes=AsyncMock(return_value=[frame]),
        load_characters=AsyncMock(return_value=characters),
        write_scene_attrs=AsyncMock(),
        save_artifact=Mock(return_value=tmp_path / "camera.json"),
    )
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_scene_dict", lambda _: copy.deepcopy(scene))
    state = SimpleNamespace(
        frame=frame,
        shots=shots,
        scene=scene,
        passport=passport,
        characters=characters,
        master=master,
        apply=apply,
        project=SimpleNamespace(id=4, data_dir=tmp_path),
        session=SimpleNamespace(commit=AsyncMock()),
        asks=[],
    )
    monkeypatch.setattr(nodes, "_read_master", lambda *_: state.master)
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *_: ("test-model", "medium"))

    async def batches(jobs, worker, commit, **kwargs):
        for job in jobs:
            await commit(await worker(job))

    async def respond(project, node_key, prompt, *args, **kwargs):
        state.asks.append(prompt)
        target_line = next(line for line in prompt.splitlines() if line.startswith("Назначенные shot_id: "))
        ids = json.loads(target_line.split(": ", 1)[1])
        rows = [_row(int(sid.split("K")[1])) for sid in ids]
        if ids[-1] == "S1-K9":
            rows[-1]["переход_к_следующему"].update(shot_id=None, тип="конец сцены")
        return json.dumps({"шоты": rows}, ensure_ascii=False)

    monkeypatch.setattr(nodes, "_run_in_batches", batches)
    monkeypatch.setattr(nodes, "_ask_text", AsyncMock(side_effect=respond))
    monkeypatch.setattr(nodes, "_ask_json", AsyncMock(side_effect=AssertionError("No repair/LLM")))
    return state


async def test_runtime_compact_inputs_exact_boundary_and_cache_invalidation(runtime):
    before = copy.deepcopy((runtime.frame.attrs, runtime.characters))
    await camera.run_camera(runtime.session, runtime.project, node_key="camera")
    assert len(runtime.asks) == 2
    assert all("UNRELATED_DO_NOT_SEND" not in prompt for prompt in runtime.asks)
    assert all('"имя":"База"' in prompt for prompt in runtime.asks)
    assert all(f'"S1-K{i}"' in runtime.asks[1] for i in range(1, 10))
    history = _history(runtime.asks[1])
    assert history["последняя_полная"] == [_row(8)]
    assert [r["shot_id"] for r in _setups(history)] == [f"S1-K{i}" for i in range(1, 8)]
    assert (runtime.frame.attrs, runtime.characters) == before
    await camera.run_camera(runtime.session, runtime.project, node_key="camera")
    assert len(runtime.asks) == 2
    runtime.characters["c02"]["имя"] = "IRRELEVANT_CHANGED"
    await camera.run_camera(runtime.session, runtime.project, node_key="camera")
    assert len(runtime.asks) == 2
    runtime.characters["c01"]["имя"] = "База изменена"
    await camera.run_camera(runtime.session, runtime.project, node_key="camera")
    assert len(runtime.asks) == 4
    runtime.master += "\nНовое правило"
    await camera.run_camera(runtime.session, runtime.project, node_key="camera")
    assert len(runtime.asks) == 6


async def test_old_checkpoint_and_progress_stay_untouched_and_are_not_reused(runtime):
    old_prompt = nodes._render(
        runtime.master,
        СЦЕНА=nodes._json(runtime.scene),
        ЛОКАЦИЯ=nodes._json(runtime.passport),
        ШОТЫ=nodes._json(runtime.shots),
        РЕЕСТР=nodes._json(nodes._registry_list(runtime.characters)),
    )
    old_key = hashlib.sha256(
        nodes._json(
            {
                "version": 1,
                "scene": runtime.scene,
                "shots": runtime.shots,
                "passport": runtime.passport,
                "registry": nodes._registry_list(runtime.characters),
                "prompt": old_prompt,
                "model": ("test-model", "medium"),
            }
        ).encode()
    ).hexdigest()
    folder = runtime.project.data_dir / "camera-received"
    folder.mkdir()
    checkpoint = folder / f"scene-001-{old_key}.json"
    progress = checkpoint.with_suffix(".progress.json")
    checkpoint.write_text(json.dumps({"source_key": old_key, "result": {"шоты": []}}), encoding="utf-8")
    progress.write_text(
        json.dumps({"source_key": old_key, "шоты": [_row(1)], "provenance": []}), encoding="utf-8"
    )
    originals = {path: path.read_bytes() for path in (checkpoint, progress)}
    await camera.run_camera(runtime.session, runtime.project, node_key="camera")
    assert len(runtime.asks) == 2
    assert '"S1-K1"' in runtime.asks[0].split("Назначенные shot_id: ", 1)[1].splitlines()[0]
    assert {path: path.read_bytes() for path in originals} == originals
    current = [
        path
        for path in folder.glob("scene-001-*.json")
        if path not in originals and ".progress." not in path.name
    ]
    assert len(current) == 1
    assert json.loads(current[0].read_text(encoding="utf-8"))["source_key"] != old_key
