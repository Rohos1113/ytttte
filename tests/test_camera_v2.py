"""Independent acceptance of extended camera-v2 transport and chunk boundaries."""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

from app.services.plan_cinema import camera_planning as camera

spec = importlib.util.spec_from_file_location("camera_resume_fixtures", Path(__file__).with_name("test_camera_resume.py"))
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)


def extended(ident, following=None):
    value = legacy.row(ident)
    value["движение"].update(задача="Сохранить внимание на действии", темп="спокойно")
    value["переход_к_следующему"] = {
        "shot_id": following, "тип": "склейка" if following else "конец сцены",
        "приём": "по действию", "обоснование": "Следующий этап исходного действия",
        "начало": "последняя поза", "конец": "следующая поза"}
    return value


@pytest.fixture
def env(tmp_path, monkeypatch):
    return legacy.env.__wrapped__(tmp_path, monkeypatch)


def test_legacy_rows_remain_accepted_but_extended_contract_is_required_on_v2():
    payload = {"шоты": [legacy.row("S1-K1")]}
    assert camera.camera_schema_problems(payload, ["S1-K1"]) == []
    assert camera.camera_schema_problems(payload, ["S1-K1"], require_extended=True)


@pytest.mark.parametrize("mutation", [
    lambda r: r["движение"].pop("задача"),
    lambda r: r["движение"].update(темп=""),
    lambda r: r["переход_к_следующему"].pop("приём"),
    lambda r: r["переход_к_следующему"].update(shot_id=4),
    lambda r: r["переход_к_следующему"].update(тип="неизвестный переход"),
    lambda r: r["переход_к_следующему"].update(обоснование=""),
])
def test_extended_required_fields_and_types(mutation):
    value = extended("S1-K1")
    assert camera.camera_schema_problems({"шоты": [value]}, ["S1-K1"], require_extended=True, check_links=True) == []
    mutation(value)
    assert camera.camera_schema_problems({"шоты": [value]}, ["S1-K1"], require_extended=True)


@pytest.mark.parametrize("position, change", [
    (0, {"shot_id": "UNKNOWN"}),
    (0, {"shot_id": None, "тип": "конец сцены"}),
    (1, {"shot_id": "S1-K1"}),
    (1, {"тип": "склейка"}),
])
def test_scene_link_coverage_cannot_end_at_chunk_boundary(position, change):
    rows = [extended("S1-K1", "S1-K2"), extended("S1-K2")]
    rows[position]["переход_к_следующему"].update(change)
    assert camera.camera_schema_problems({"шоты": rows}, ["S1-K1", "S1-K2"], require_extended=True, check_links=True)


def test_schema_does_not_make_artistic_quality_judgements():
    value = extended("S1-K1")
    value["движение"].update(тип="Авторский эксперимент", задача="Осознанный повтор", темп="резко")
    assert camera.camera_schema_problems({"шоты": [value]}, ["S1-K1"], require_extended=True, check_links=True) == []


async def test_two_shots_full_coverage_separate_attrs_immutable_source(env):
    env.shots[:] = legacy.source_shots(2)
    env.shots[1]["съемка"]["конец"].update(план="общий", фокус="Весь стол резкий")
    before = copy.deepcopy(env.frame.attrs)
    await camera.run_camera(env.session, env.project, node_key="camera")
    assert env.frame.attrs == before
    env.apply.write_scene_attrs.assert_awaited_once()
    payload = env.apply.write_scene_attrs.await_args.args[3]
    assert set(payload) == {"постановка_камеры"}
    rows = payload["постановка_камеры"]["шоты"]
    assert [r["shot_id"] for r in rows] == ["S1-K1", "S1-K2"]
    assert rows[1]["камера_начало"]["крупность"] == "крупный"
    assert rows[1]["камера_конец"]["крупность"] == "общий"
    assert rows[1]["камера_конец"]["фокус"] == "Весь стол резкий"
    env.ask.assert_not_awaited()
    env.master.assert_not_called()


async def test_eight_boundary_points_to_ninth_without_llm_chunks(env):
    env.shots[:] = legacy.source_shots(9)
    before = copy.deepcopy(env.frame.attrs)
    await camera.run_camera(env.session, env.project, node_key="camera")
    env.ask.assert_not_awaited()
    assert env.frame.attrs == before
    rows = env.apply.write_scene_attrs.await_args.args[3]["постановка_камеры"]["шоты"]
    assert [r["shot_id"] for r in rows] == [f"S1-K{i}" for i in range(1, 10)]
    assert rows[7]["переход_к_следующему"]["shot_id"] == "S1-K9"
    assert rows[7]["переход_к_следующему"]["тип"] != "конец сцены"
    assert rows[8]["переход_к_следующему"]["тип"] == "конец сцены"
    env.apply.write_scene_attrs.assert_awaited_once()


async def test_nonextended_checkpoint_cannot_rescue_missing_current_filming(tmp_path, monkeypatch):
    old = legacy.env.__wrapped__(tmp_path, monkeypatch)
    key, checkpoint, _ = legacy.paths(old)
    checkpoint.parent.mkdir(parents=True)
    text = json.dumps({"source_key": key, "result": {"шоты": [legacy.row(s["id"]) for s in old.shots]}}, ensure_ascii=False)
    checkpoint.write_text(text, encoding="utf-8")
    del old.shots[-1]["съемка"]
    with pytest.raises(ValueError, match="перезапустите Шоты"):
        await camera.run_camera(old.session, old.project, node_key="camera")
    old.ask.assert_not_awaited()
    old.apply.write_scene_attrs.assert_not_awaited()
    old.apply.save_artifact.assert_not_called()
    old.session.commit.assert_not_awaited()
    assert checkpoint.read_text(encoding="utf-8") == text
