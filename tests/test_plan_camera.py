import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import camera_planning as camera
from app.services.plan_cinema import nodes

spec = importlib.util.spec_from_file_location("plan_camera_filming_fixture", Path(__file__).with_name("test_shots_filming_wiring.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


def test_static_movement_allows_empty_path_strings():
    payload = {"шоты": [row()]}
    payload["шоты"][0]["движение"] = {"тип": "удержание позиции", "начало": "", "траектория": "", "окончание": ""}
    assert camera.camera_schema_problems(payload, ["S1-K1"]) == []


def row(ident="S1-K1"):
    view = {"положение": "юг", "высота": "глаза", "цель": "c03", "видимые_персонажи": [
        {"код": "c03", "видимость": "целиком", "положение": "справа"}], "видимое_пространство": "дверь слева"}
    return {"shot_id": ident, "крупность": "ОБЩИЙ", "ракурс": {
        "горизонтальный": "фронт", "вертикальный": "уровень глаз", "показ": "объективный"},
        "камера_начало": copy.deepcopy(view), "камера_конец": copy.deepcopy(view),
        "движение": {"тип": "статика", "начало": "юг", "траектория": "нет", "окончание": "юг"}}


@pytest.mark.parametrize("change", [
    lambda p: p["шоты"].append(row()),
    lambda p: p["шоты"][0].update(shot_id="UNKNOWN"),
    lambda p: p["шоты"][0]["камера_начало"].update(видимые_персонажи="c03"),
    lambda p: p["шоты"][0]["ракурс"].pop("показ"),
])
def test_schema_exact_coverage_and_types(change):
    payload = {"шоты": [row()]}
    assert camera.camera_schema_problems(payload, ["S1-K1"]) == []
    change(payload)
    assert camera.camera_schema_problems(payload, ["S1-K1"])


@pytest.fixture
def env(tmp_path, monkeypatch):
    shots = fixture.raw_shots()
    shots[0]["пространство"]["state"] = {"journal": "MUSTNOTSEND"}
    frame = SimpleNamespace(attrs={"кадры": shots, "паспорт_локации": {"id": "home"}})
    registry = {"c01": {"id": "c01", "имя": "Отец"}, "c02": {"id": "c02", "имя": "Сын"}}
    apply = SimpleNamespace(load_scenes=AsyncMock(return_value=[frame]),
        load_characters=AsyncMock(return_value=registry), write_scene_attrs=AsyncMock(),
        save_artifact=Mock(return_value=tmp_path / "camera.json"))
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_scene_dict", lambda f: {"id": "uuid1", "номер": 1, "сцена": "Входит"})
    monkeypatch.setattr(nodes, "_read_master", Mock(side_effect=AssertionError("No camera prompt")))
    monkeypatch.setattr(nodes, "node_llm_choice", Mock(side_effect=AssertionError("No LLM model choice")))
    ask = AsyncMock(side_effect=AssertionError("No camera LLM"))
    monkeypatch.setattr(nodes, "_ask_text", ask)
    monkeypatch.setattr(nodes, "_ask_json", AsyncMock(side_effect=AssertionError("No auto repair")))
    return SimpleNamespace(frame=frame, apply=apply, ask=ask,
        project=SimpleNamespace(id=4, data_dir=tmp_path), session=SimpleNamespace(commit=AsyncMock()))


@pytest.mark.asyncio
async def test_separate_camera_attrs_immutable_shots_and_fresh_source_key(env):
    before = copy.deepcopy(env.frame.attrs)
    result = await camera.run_camera(env.session, env.project, node_key="camera")
    assert env.frame.attrs == before
    write = env.apply.write_scene_attrs.await_args.args[3]
    assert set(write) == {"постановка_камеры"}
    rows = write["постановка_камеры"]["шоты"]
    assert [r["shot_id"] for r in rows] == [s["id"] for s in env.frame.attrs["кадры"]]
    assert rows[0]["камера_начало"]["положение"] == before["кадры"][0]["съемка"]["начало"]["точка"]
    assert "шотов 2" in result.reply_text
    key = write["постановка_камеры"]["source_key"]
    await camera.run_camera(env.session, env.project, node_key="camera")
    assert env.apply.write_scene_attrs.await_args.args[3]["постановка_камеры"]["source_key"] == key
    env.frame.attrs["кадры"][0]["действие"] = "Изменено"
    await camera.run_camera(env.session, env.project, node_key="camera")
    assert env.apply.write_scene_attrs.await_args.args[3]["постановка_камеры"]["source_key"] != key
    env.ask.assert_not_awaited()
    assert not (env.project.data_dir / "camera-received").exists()


@pytest.mark.asyncio
async def test_invalid_source_never_writes_or_retries_even_with_old_camera(env):
    env.frame.attrs["постановка_камеры"] = {"source_key": "OLD", "шоты": [row(s["id"]) for s in env.frame.attrs["кадры"]]}
    env.frame.attrs["кадры"][0]["съемка"]["начало"]["видимые"][0]["код"] = "c03"
    before = copy.deepcopy(env.frame.attrs)
    with pytest.raises(ValueError, match="c03 нет в реестре"):
        await camera.run_camera(env.session, env.project, node_key="camera")
    env.ask.assert_not_awaited()
    env.apply.write_scene_attrs.assert_not_awaited()
    env.apply.save_artifact.assert_not_called()
    env.session.commit.assert_not_awaited()
    assert env.frame.attrs == before
    assert not list(env.project.data_dir.glob("camera-received/*.json"))


@pytest.mark.asyncio
async def test_invalid_late_scene_never_publishes_earlier_valid_scene(env):
    invalid = SimpleNamespace(attrs={"кадры": fixture.raw_shots()})
    invalid.attrs["кадры"][-1]["съемка"]["стык"]["следующий"] = "UNKNOWN"
    env.apply.load_scenes.return_value = [env.frame, invalid]
    before = copy.deepcopy((env.frame.attrs, invalid.attrs))
    with pytest.raises(ValueError, match="непосредственно следующий шот"):
        await camera.run_camera(env.session, env.project, node_key="camera")
    env.ask.assert_not_awaited()
    env.apply.write_scene_attrs.assert_not_awaited()
    env.apply.save_artifact.assert_not_called()
    env.session.commit.assert_not_awaited()
    assert (env.frame.attrs, invalid.attrs) == before
