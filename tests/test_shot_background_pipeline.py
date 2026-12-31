"""Сквозной фон_код: Логика → Пространство → Шоты → промты/референс картинки."""
from __future__ import annotations

import copy
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.services.plan_cinema import direct_shot_images as direct_images
from app.services.plan_cinema import image_prompt_refs_v2 as refs_v2
from app.services.plan_cinema import shot_inputs
from app.services.plan_cinema import space_frames as sf
from tests.test_direct_shot_prompts import data
from tests.test_plan_cinema_prompts_v2 import TEMPLATE

ROOT = "istvaan_ruins_bunkers"
STREET = f"{ROOT}__street"
GALLERY = f"{ROOT}__gallery"


def _units_logic() -> dict:
    """Envelope with one scene, as saved by the current Logic node."""
    return {
        "сцены": [{
            "номер": 13,
            "код_локации": ROOT,
            "дочерние_фоны": [
                {"код": STREET, "название": "улица перед входами", "родитель": ROOT,
                 "что_видно": "Обгоревшие дома и лестницы; галерея за дверями не видна."},
                {"код": GALLERY, "название": "поперечная галерея", "родитель": ROOT,
                 "что_видно": "Красные светильники, скамьи и северный затвор; улица снаружи."},
            ],
            "начальное_состояние": [
                {"код": "c01", "имя": "Варн", "место": "у входа", "поза": "стоит",
                 "взгляд": "вперёд", "держит": [], "виден": True},
            ],
            "единицы": [
                {"порядок": 1, "фон_код": STREET, "кто": "Варн", "кто_код": "c01",
                 "что_делает": "идёт по улице к лестнице",
                 "до": {"место": "у входа", "поза": "стоит", "взгляд": "вперёд", "держит": [], "виден": True},
                 "после": {"место": "на улице у лестницы", "поза": "идёт", "взгляд": "вперёд", "держит": [], "виден": True}},
                {"порядок": 2, "фон_код": GALLERY, "кто": "Варн", "кто_код": "c01",
                 "что_делает": "входит в галерею",
                 "до": {"место": "на улице у лестницы", "поза": "идёт", "взгляд": "вперёд", "держит": [], "виден": True},
                 "после": {"место": "в галерее у дверей", "поза": "стоит", "взгляд": "вглубь", "держит": [], "виден": True}},
                {"порядок": 3, "фон_код": GALLERY, "кто": "Варн", "кто_код": "c01",
                 "что_делает": "садится на скамью",
                 "до": {"место": "в галерее у дверей", "поза": "стоит", "взгляд": "вглубь", "держит": [], "виден": True},
                 "после": {"место": "в галерее на скамье", "поза": "сидит", "взгляд": "вглубь", "держит": [], "виден": True}},
            ],
        }],
    }


def test_space_frames_carry_unit_background_code() -> None:
    frames = sf.frames_from_logic(_units_logic(), scene_number=13, characters=[], items=[])
    assert [frame["фон_код"] for frame in frames] == [STREET, GALLERY, GALLERY]
    assert all(frame["фон_код"] in (ROOT, STREET, GALLERY) for frame in frames)


def _space_payload(frames: list[dict]) -> dict:
    rows = []
    for frame in frames:
        row: dict = {"id": frame["id"]}
        for side in ("до", "после"):
            people = []
            for person in frame[side]["персонажи"]:
                people.append({
                    "код": person["код"], "имя": person["имя"],
                    "где": person.get("где") or "у входа",
                    "поза": person.get("поза") or "стоит",
                    "корпус": "к входу",
                    "взгляд": person.get("взгляд") or "вперёд",
                    "руки": "обе руки опущены вдоль тела",
                })
            row[side] = {"персонажи": people, "предметы": []}
        rows.append(row)
    return {"кадры": rows}


def test_space_merge_keeps_code_and_rejects_model_assigned_code() -> None:
    characters = [{"id": "c01", "имя": "Варн"}]
    frames = sf.frames_from_logic(_units_logic(), scene_number=13, characters=characters, items=[])
    payload = _space_payload(frames)
    merged, problems = sf.validate_and_merge(payload, frames)
    assert problems == []
    assert [frame["фон_код"] for frame in merged] == [STREET, GALLERY, GALLERY]
    payload["кадры"][1]["фон_код"] = STREET  # модель не назначает фон
    _, problems = sf.validate_and_merge(payload, frames)
    assert any("фон_код" in problem for problem in problems)


def test_legacy_logic_keeps_empty_code_and_old_fallback() -> None:
    legacy = {"таймлайн": [{"порядок": 1, "кто": "Варн", "кто_код": "c01", "что_делает": "входит"}]}
    frames = sf.frames_from_logic(legacy, scene_number=1, characters=[], items=[])
    assert frames[0]["фон_код"] == ""
    rows = [{"id": "S1-K1", "логика_ids": [1], "фон_код": "f16"}]
    shot_inputs.assign_shot_backgrounds(rows, legacy)
    assert rows[0]["фон_код"] == "f16"
    assert shot_inputs.shot_background_problems(rows, legacy) == []


def test_assign_backgrounds_from_covered_units_ignores_model_guess() -> None:
    logic = _units_logic()
    rows = [
        {"id": "S13-K1", "логика_ids": [1], "фон_код": GALLERY},  # модель угадала неверно
        {"id": "S13-K2", "логика_ids": [2, 3], "фон_код": ""},
        {"id": "S13-K3", "логика_ids": [1], "фон_код": STREET},
    ]
    shot_inputs.assign_shot_backgrounds(rows, logic)
    assert [row["фон_код"] for row in rows] == [STREET, GALLERY, STREET]
    assert shot_inputs.shot_background_problems(rows, logic) == []


def test_shot_cannot_merge_two_backgrounds() -> None:
    logic = _units_logic()
    rows = [
        {"id": "S13-K1", "логика_ids": [1, 2], "фон_код": ""},
        {"id": "S13-K2", "логика_ids": [3], "фон_код": GALLERY},
    ]
    shot_inputs.assign_shot_backgrounds(rows, logic)
    problems = shot_inputs.shot_background_problems(rows, logic)
    assert any("разными фонами" in problem for problem in problems)
    # Тот же mixed-шот ловится общим валидатором Шотов, а не только helper'ом.
    from app.services.plan_cinema.adaptive_shots import validate_scene_shots

    issues = validate_scene_shots(
        rows, {"номер": 13, "начальное_состояние": {}}, {"реплики": []},
        registry=[], logic=logic,
    )
    assert any("разными фонами" in issue for issue in issues)


def test_shot_with_wrong_code_is_rejected() -> None:
    logic = _units_logic()
    rows = [{"id": "S13-K1", "логика_ids": [1], "фон_код": GALLERY}]
    problems = shot_inputs.shot_background_problems(rows, logic)
    assert any("не совпадает" in problem for problem in problems)


def test_declared_child_and_root_only_are_accepted() -> None:
    logic = _units_logic()
    rows = [
        {"id": "S13-K1", "логика_ids": [1], "фон_код": STREET},
        {"id": "S13-K2", "логика_ids": [3], "фон_код": GALLERY},
    ]
    assert shot_inputs.shot_background_problems(rows, logic) == []
    assert shot_inputs.declared_backgrounds(logic) == {ROOT, STREET, GALLERY}
    # Старые данные: у единицы нет фон_код — берётся корень сцены.
    old_style = {"сцены": [{"номер": 1, "код_локации": ROOT, "единицы": [
        {"порядок": 1, "кто": "Варн", "что_делает": "входит"},
    ]}]}
    rows = [{"id": "S1-K1", "логика_ids": [1], "фон_код": ROOT}]
    assert shot_inputs.shot_background_problems(rows, old_style) == []
    assert shot_inputs.unit_backgrounds(old_style) == {1: ROOT}


def _child_setup(monkeypatch):
    """Shots data with a root background and one child background card."""
    shot, attrs, chars, base_location = data()
    root = attrs["паспорт_локации"]["id"]
    frame = SimpleNamespace(uuid="scene-13", attrs=attrs, number=13)
    shot["фон_код"] = root
    attrs["кадры"][1]["фон_код"] = f"{root}__gallery"
    backgrounds = {
        root: {**base_location, "id": root, "location_code": root, "location_id": root,
               "background_plan_version": 2},
        f"{root}__gallery": {**base_location, "id": f"{root}__gallery",
                             "location_code": f"{root}__gallery", "location_id": root,
                             "background_plan_version": 2, "child": True,
                             "parent": root, "ancestors": [root], "key": "child-ref",
                             "sha256": "b" * 64, "prompt": "Child gallery geometry"},
    }

    def fake_reference_info(project, attrs_):
        code = attrs_["location_code"]
        source = backgrounds[code]
        return {**source, "code": code, "ready": True,
                "path": f"/tmp/{code}.png"}

    monkeypatch.setattr("app.services.plan_cinema.background_reference.reference_info",
                        fake_reference_info)
    return frame, attrs, chars, backgrounds, root


def test_compile_cards_selects_exact_background_reference_per_shot(monkeypatch):
    frame, attrs, chars, backgrounds, root = _child_setup(monkeypatch)
    cards, selected = direct_images.compile_cards(
        SimpleNamespace(data_dir="/tmp", meta={}), frame, chars, backgrounds, TEMPLATE,
        allow_unready_location=True,
    )
    child = f"{root}__gallery"
    assert selected[0]["image_prompt"]["location"]["code"] == root
    assert selected[1]["image_prompt"]["location"]["code"] == child
    assert selected[1]["image_prompt"]["status"] == "ready", selected[1]["image_prompt"]["reasons"]
    by_id = {card["id"]: card for card in cards}
    assert by_id[selected[1]["id"]]["image_prompt"]["location"]["code"] == child


def test_missing_child_reference_blocks_instead_of_using_parent(monkeypatch):
    frame, attrs, chars, backgrounds, root = _child_setup(monkeypatch)
    child = f"{root}__gallery"
    backgrounds.pop(child)
    with pytest.raises(ValueError, match="не найден в локациях"):
        direct_images.compile_cards(
            SimpleNamespace(data_dir="/tmp", meta={}), frame, chars, backgrounds, TEMPLATE,
            allow_unready_location=True,
        )


def test_legacy_scene_background_still_used_for_shots_without_code(monkeypatch):
    frame, attrs, chars, backgrounds, root = _child_setup(monkeypatch)
    for card in attrs["кадры"]:
        card.pop("фон_код", None)
    attrs["фон"] = root
    cards, selected = direct_images.compile_cards(
        SimpleNamespace(data_dir="/tmp", meta={}), frame, chars, backgrounds, TEMPLATE,
        allow_unready_location=True,
    )
    assert [card["image_prompt"]["location"]["code"] for card in selected] == [root, root]


async def test_resolve_card_refs_uses_child_reference_for_child_shot(monkeypatch, tmp_path):
    """Картинка ребёнка берёт референс дочернего фона, а не родителя."""
    child = "home__gallery"
    png = tmp_path / "backgrounds" / "topdown" / "gallery.png"
    png.parent.mkdir(parents=True)
    Image.new("RGB", (24, 40), "blue").save(png)
    sha = hashlib.sha256(png.read_bytes()).hexdigest()
    location = {"code": child, "id": child, "location_id": "home", "key": "child-key",
                "sha256": sha, "path": str(png), "ready": True, "prompt": "Child gallery",
                "layout": "two_views_9x16", "instruction": "Use the full gallery reference.",
                "view_orientations": {"upper": "north", "lower": "south"}}
    card = {"id": "S13-K1", "фон_код": child,
            "съемка": {"точность": "одна картинка", "стык": {"следующий": None, "тип": "конец сцены"}},
            "image_prompt": {"version": 2, "status": "ready", "reasons": [],
                                "source_fingerprint": "fp",
                                "location": copy.deepcopy(location),
                                "start": {"prompt": "Промт галереи", "visible_characters": [],
                                          "location": copy.deepcopy(location)},
                                "end": None}}
    scene = SimpleNamespace(number=13, uuid="scene-13",
                            attrs={"фон": "", "кадры": [copy.deepcopy(card)],
                                   "паспорт_локации": {"id": "home"}})
    monkeypatch.setattr(refs_v2, "_current_sources", AsyncMock(return_value=([scene], {}, {})))
    from app.services import media_route
    from app.services.plan_cinema import direct_shot_images, locations_render, shots_render

    monkeypatch.setattr(locations_render, "load_locations",
                        AsyncMock(return_value={child: location}))
    seen: list[dict] = []

    def fake_location_reference(project, attrs, backgrounds, shot=None, **kwargs):
        seen.append({"scene": attrs.get("фон"), "card": (shot or {}).get("фон_код")})
        assert backgrounds == {child: location}
        return copy.deepcopy(location)

    monkeypatch.setattr(direct_shot_images, "location_reference", fake_location_reference)
    monkeypatch.setattr(media_route, "image_provider_for", lambda slug: "pay52")
    monkeypatch.setattr(shots_render, "_model_settings", lambda project: {"model_slug": "offline"})
    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    resolved = await refs_v2.resolve_card_refs(None, project, card)
    assert resolved.refs == [png]
    assert resolved.prompt == "Промт галереи"
    assert seen == [{"scene": "", "card": child}]
