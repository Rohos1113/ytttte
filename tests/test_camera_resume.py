"""Unified camera ignores old response caches; pure legacy recovery remains tested."""
from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.plan_cinema import camera_planning as camera
from app.services.plan_cinema import nodes

spec = importlib.util.spec_from_file_location("resume_filming_fixture", Path(__file__).with_name("test_shots_filming_wiring.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


def row(ident):
    endpoint = {"положение": "юг", "высота": "глаза", "цель": "c03", "видимые_персонажи": [
        {"код": "c03", "видимость": "целиком", "положение": "справа"}], "видимое_пространство": "дверь слева"}
    return {"shot_id": ident, "крупность": "ОБЩИЙ", "ракурс": {
        "горизонтальный": "фронт", "вертикальный": "уровень глаз", "показ": "объективный"},
        "камера_начало": copy.deepcopy(endpoint), "камера_конец": copy.deepcopy(endpoint),
        "движение": {"тип": "статика", "начало": "", "траектория": "", "окончание": ""}}


def source_shots(count):
    template = fixture.raw_shots()[0]
    shots = []
    for index in range(1, count + 1):
        shot = copy.deepcopy(template)
        shot["id"] = f"S1-K{index}"
        shot["съемка"]["стык"].update(
            следующий=f"S1-K{index + 1}" if index < count else None,
            тип="склейка" if index < count else "конец сцены",
        )
        shots.append(shot)
    return shots


@pytest.fixture
def env(tmp_path, monkeypatch):
    shots = source_shots(5)
    registry = [{"id": "c01", "имя": "Отец"}, {"id": "c02", "имя": "Сын"}]
    scene = {"id": "uuid1", "номер": 1, "сцена": "Одна сцена"}
    passport = {"id": "home"}
    frame = SimpleNamespace(attrs={"кадры": shots, "паспорт_локации": passport})
    apply = SimpleNamespace(load_scenes=AsyncMock(return_value=[frame]), load_characters=AsyncMock(return_value={r["id"]: r for r in registry}),
                            write_scene_attrs=AsyncMock(), save_artifact=Mock(return_value=tmp_path / "camera.json"))
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "_scene_dict", lambda f: copy.deepcopy(scene))
    master = Mock(side_effect=AssertionError("Unified camera must not read a prompt"))
    monkeypatch.setattr(nodes, "_read_master", master)
    monkeypatch.setattr(nodes, "node_llm_choice", Mock(side_effect=AssertionError("No model choice")))
    ask = AsyncMock(side_effect=AssertionError("Camera must not call LLM"))
    monkeypatch.setattr(nodes, "_ask_text", ask)
    monkeypatch.setattr(nodes, "_ask_json", AsyncMock(side_effect=AssertionError("No repair")))
    return SimpleNamespace(frame=frame, apply=apply, ask=ask, shots=shots, scene=scene, passport=passport,
                           registry=registry, master=master, project=SimpleNamespace(id=4, data_dir=tmp_path),
                           session=SimpleNamespace(commit=AsyncMock()))


def paths(env):
    # Old transport files are adversarial inputs, not a key the new node uses.
    key = "LEGACY-RESPONSE-CACHE"
    checkpoint = env.project.data_dir / "camera-received" / f"scene-001-{key}.json"
    return key, checkpoint, checkpoint.with_suffix(".progress.json")


def raw_prefix(folder, rows, *, suffix="aborted", sidecar=True):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"attempt-{suffix}.txt").write_text(
        '{"шоты": [' + ",".join(json.dumps(item, ensure_ascii=False) for item in rows) + ', {"shot_id":', encoding="utf-8")
    if sidecar:
        (folder / f"attempt-{suffix}.json").write_text(json.dumps({"complete": False, "chars": 1}), encoding="utf-8")


def published(env):
    return env.apply.write_scene_attrs.await_args.args[3]["постановка_камеры"]


async def test_aborted_three_of_five_is_ignored_and_all_current_shots_exported(env):
    _, checkpoint, _ = paths(env)
    raw_prefix(checkpoint.with_suffix(""), [row(f"S1-K{i}") for i in range(1, 4)])
    before = copy.deepcopy(env.frame.attrs)
    await camera.run_camera(env.session, env.project, node_key="camera")
    env.ask.assert_not_awaited()
    env.master.assert_not_called()
    assert env.frame.attrs == before
    assert [r["shot_id"] for r in published(env)["шоты"]] == [s["id"] for s in env.shots]
    assert published(env)["source"] == "shots.съемка"
    assert not checkpoint.exists()


async def test_invalid_old_prefix_cannot_override_valid_current_filming(env):
    _, checkpoint, _ = paths(env)
    bad = row("S1-K3")
    bad["ракурс"].pop("показ")
    raw_prefix(checkpoint.with_suffix(""), [row("S1-K1"), row("S1-K2"), bad, row("S1-K4")])
    await camera.run_camera(env.session, env.project, node_key="camera")
    env.ask.assert_not_awaited()
    assert len(published(env)["шоты"]) == 5
    assert published(env)["шоты"][2]["камера_начало"]["положение"] == env.shots[2]["съемка"]["начало"]["точка"]


async def test_existing_complete_checkpoint_is_not_reused_even_with_matching_ids(env):
    key, checkpoint, _ = paths(env)
    checkpoint.parent.mkdir(parents=True)
    text = json.dumps({"source_key": key, "result": {"шоты": [row(s["id"]) for s in env.shots]}}, ensure_ascii=False)
    checkpoint.write_text(text, encoding="utf-8")
    await camera.run_camera(env.session, env.project, node_key="camera")
    env.ask.assert_not_awaited()
    env.apply.write_scene_attrs.assert_awaited_once()
    assert published(env)["source_key"] != key
    assert published(env)["шоты"][0]["крупность"] == env.shots[0]["съемка"]["начало"]["план"]
    assert checkpoint.read_text(encoding="utf-8") == text


async def test_unrelated_source_and_wrong_progress_are_not_read(env):
    _, checkpoint, progress = paths(env)
    raw_prefix(checkpoint.parent / "scene-001-UNRELATED", [row(s["id"]) for s in env.shots])
    progress.write_text("broken JSON must never be parsed", encoding="utf-8")
    await camera.run_camera(env.session, env.project, node_key="camera")
    env.ask.assert_not_awaited()
    assert [r["shot_id"] for r in published(env)["шоты"]] == [s["id"] for s in env.shots]
    assert progress.read_text(encoding="utf-8") == "broken JSON must never be parsed"


async def test_nineteen_shots_have_exact_coverage_and_links_without_model_batches(env):
    env.shots[:] = source_shots(19)
    await camera.run_camera(env.session, env.project, node_key="camera")
    env.ask.assert_not_awaited()
    rows = published(env)["шоты"]
    assert [r["shot_id"] for r in rows] == [s["id"] for s in env.shots]
    for index, r in enumerate(rows):
        assert r["переход_к_следующему"]["shot_id"] == (rows[index + 1]["shot_id"] if index + 1 < len(rows) else None)
    env.apply.write_scene_attrs.assert_awaited_once()


async def test_cancellation_during_preflight_never_writes_or_resumes_old_rows(env):
    _, checkpoint, progress = paths(env)
    raw_prefix(checkpoint.with_suffix(""), [row("S1-K1"), row("S1-K2"), row("S1-K3")], suffix="cancel")
    before = copy.deepcopy(env.frame.attrs)
    env.apply.load_characters.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await camera.run_camera(env.session, env.project, node_key="camera")
    env.apply.write_scene_attrs.assert_not_awaited()
    env.session.commit.assert_not_awaited()
    env.apply.save_artifact.assert_not_called()
    assert env.frame.attrs == before
    assert not progress.exists()
    env.apply.load_characters.side_effect = None
    await camera.run_camera(env.session, env.project, node_key="camera")
    assert len(published(env)["шоты"]) == 5
    env.ask.assert_not_awaited()


def test_legacy_recover_prefix_retains_complete_rows_from_truncated_response(tmp_path):
    rows = [row(f"S1-K{i}") for i in range(1, 4)]
    raw_prefix(tmp_path, rows)
    recovered, origin = camera._recover_prefix(tmp_path, [f"S1-K{i}" for i in range(1, 6)])
    assert recovered == rows
    assert origin.endswith("attempt-aborted.txt")


def test_legacy_invalid_prefix_stops_at_first_bad_row_and_is_deep_copied():
    rows = [row(f"S1-K{i}") for i in range(1, 5)]
    rows[2]["ракурс"].pop("показ")
    accepted = camera._valid_prefix(rows, [f"S1-K{i}" for i in range(1, 5)])
    assert accepted == rows[:2]
    accepted[0]["камера_начало"]["цель"] = "changed"
    assert rows[0]["камера_начало"]["цель"] == "c03"


def test_legacy_recover_requires_sidecar_and_ordered_ids(tmp_path):
    raw_prefix(tmp_path, [row("S1-K2"), row("S1-K1")], suffix="wrong-order")
    raw_prefix(tmp_path, [row("S1-K1")], suffix="no-sidecar", sidecar=False)
    assert camera._recover_prefix(tmp_path, ["S1-K1", "S1-K2"]) == ([], "")
