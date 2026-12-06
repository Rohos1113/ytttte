"""Explicit scene scope cannot publish to unrelated scenes or shared backgrounds."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.models import Entity
from app.services.plan_cinema import background_planning as bg
from app.services.plan_cinema import image_prompts_v2_runner as prompts
from app.services.plan_cinema import nodes
from tests.test_background_planning import answer, frame


@pytest.fixture
def bg_runtime(tmp_path, monkeypatch):
    frames = [frame(number) for number in range(1, 19)]
    for current in frames:
        current.attrs["фон"] = "f16"
        current.attrs["постановка_фонов"] = {"фон": "f16", "previous": current.number}
    old = Entity(project_id=4, type="background", code="f16", name="Shared set",
                 attrs={"location_id": "home", "background_plan_version": 2, "archived": False,
                        "виды": [{"id": "old-view"}], "промт": "Keep shared prompt"})
    entities = [old]

    async def execute(statement):
        return SimpleNamespace(scalars=lambda: iter(entities), scalar_one=lambda: entities[-1])

    async def write_entities(session, project, *, backgrounds):
        value = backgrounds[0]
        assert value["id"] != "f16", "Partial run cannot edit a shared existing background"
        entities.append(Entity(project_id=4, type="background", code=value["id"], name=value["место"], attrs={"промт": value["промт"]}))

    async def write_attrs(session, project, scene_id, patch):
        selected = next(f for f in frames if str(f.uuid) == scene_id)
        selected.attrs = {**selected.attrs, **copy.deepcopy(patch)}

    apply = SimpleNamespace(load_scenes=AsyncMock(return_value=frames), write_entities=AsyncMock(side_effect=write_entities),
                            write_scene_attrs=AsyncMock(side_effect=write_attrs), save_artifact=Mock(return_value=tmp_path / "bg.json"))
    session = SimpleNamespace(execute=AsyncMock(side_effect=execute), commit=AsyncMock(), rollback=AsyncMock())
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *args: ("test", "medium"))

    async def batches(jobs, worker, commit, **kwargs):
        for job in jobs:
            await commit(await worker(job))

    monkeypatch.setattr(nodes, "_run_in_batches", batches)
    shots = bg.build_jobs([frames[0]], "{{ШОТЫ}}", ("test", "medium"))[0]["shots"]
    ask = AsyncMock(return_value=json.dumps(answer(shots)))
    monkeypatch.setattr(nodes, "_ask_text", ask)
    return SimpleNamespace(frames=frames, entities=entities, old=old, apply=apply, session=session, ask=ask,
                           project=SimpleNamespace(id=4, data_dir=tmp_path))


async def test_background_scene1_uses_fresh_code_and_preserves_other17_and_shared_entity(bg_runtime):
    r = bg_runtime
    others = copy.deepcopy([f.attrs for f in r.frames[1:]])
    old = copy.deepcopy(r.old.attrs)
    await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ШОТЫ}}", scene_numbers=[1])
    assert [f.attrs for f in r.frames[1:]] == others
    assert r.old.attrs == old
    assert r.frames[0].attrs["фон"] == "f17"
    assert r.entities[-1].code == "f17"
    assert r.entities[-1].attrs["location_reference_code"] == "f16"
    assert r.frames[0].attrs["постановка_фонов"]["location_reference_code"] == "f16"
    assert r.apply.write_scene_attrs.await_count == 1
    assert r.apply.write_scene_attrs.await_args.args[2] == "uuid1"
    assert r.ask.await_count == 1
    prompt = r.ask.await_args.args[2]
    assert "S1-K1" in prompt and "S2-K1" not in prompt
    artifact = r.apply.save_artifact.call_args.args[3]
    assert artifact["архивировано_старых_карточек"] == 0


async def test_partial_background_catalog_preserves_old_reference_rows(bg_runtime):
    from app.services.plan_cinema.apply import artifact_path

    r = bg_runtime
    old_row = {"фон": "f16", "location_id": "home", "паспорт": {"id": "home"}, "source_key": "old-original"}
    path = artifact_path(r.project, "backgrounds", "backgrounds-v2.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 2, "локации": [old_row]}), encoding="utf-8")
    await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ШОТЫ}}", scene_numbers=[1])
    published = r.apply.save_artifact.call_args.args[3]
    assert published["локации"][0] == old_row
    assert [row["фон"] for row in published["локации"]] == ["f16", "f17"]


async def test_repeated_partial_background_keeps_original_reference_root(bg_runtime):
    r = bg_runtime
    await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ШОТЫ}}", scene_numbers=[1])
    first = r.entities[-1]
    assert first.code == "f17" and first.attrs["location_reference_code"] == "f16"
    expected_snapshot = {**copy.deepcopy(r.old.attrs), "id": "f16", "location_code": "f16"}
    assert first.attrs["location_reference_attrs"] == expected_snapshot
    before = copy.deepcopy(first.attrs)
    await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ШОТЫ}}", scene_numbers=[1])
    assert r.entities[-1].code == "f18"
    assert r.entities[-1].attrs["location_reference_code"] == "f16"
    assert r.entities[-1].attrs["location_reference_attrs"] == expected_snapshot
    assert first.attrs == before


async def test_ambiguous_partial_reference_roots_fail_before_any_write(bg_runtime):
    r = bg_runtime
    r.entities.append(Entity(project_id=4, type="background", code="f20", name="Other source",
                             attrs={"location_id": "home", "background_plan_version": 2}))
    r.frames[1].attrs["фон"] = "f20"
    jobs = bg.build_jobs(r.frames[:2], "{{ШОТЫ}}", ("test", "medium"))
    answers = [{**job, "result": answer(job["shots"])} for job in jobs]
    with pytest.raises(ValueError, match="разные (исходные референсы|снимки исходного референса)"):
        await bg._publish(r.session, r.project, jobs, answers, r.apply, partial=True)
    r.apply.write_entities.assert_not_awaited()
    r.apply.write_scene_attrs.assert_not_awaited()


@pytest.mark.parametrize("scope", [[], [0], [-1], [True], [1, 1], [99], [1, 99], "1"])
async def test_bad_background_scope_has_no_model_artifact_or_write(bg_runtime, scope):
    r = bg_runtime
    with pytest.raises(ValueError):
        await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ШОТЫ}}", scene_numbers=scope)
    r.ask.assert_not_awaited()
    r.apply.write_entities.assert_not_awaited()
    r.apply.write_scene_attrs.assert_not_awaited()
    r.apply.save_artifact.assert_not_called()
    r.session.execute.assert_not_awaited()
    r.session.commit.assert_not_awaited()


@pytest.fixture
def prompt_runtime(tmp_path, monkeypatch):
    frames = [frame(number) for number in range(1, 19)]
    for current in frames:
        current.image_prompt = f"Original scene {current.number}"
    compile_sources, fingerprint_sources = [], []

    def build(selected, characters, backgrounds, template):
        compile_sources.append([f.number for f in selected])
        entries = []
        for scene in selected:
            cards = copy.deepcopy(scene.attrs["кадры"])
            cards[0]["промт_картинки"] = f"Compiled scene {scene.number}"
            entries.append({"scene_uuid": str(scene.uuid), "cards": cards})
        return {"entries": entries, "counts": {"ready": len(entries), "blocked": 0, "skipped": 0},
                "source_fingerprint": tuple(f.number for f in selected)}

    def fingerprint(selected, *args):
        fingerprint_sources.append([f.number for f in selected])
        return tuple(f.number for f in selected)

    async def write_attrs(session, project, scene_id, patch):
        target = next(f for f in frames if str(f.uuid) == scene_id)
        target.attrs = {**target.attrs, **copy.deepcopy(patch)}

    apply = SimpleNamespace(load_scenes=AsyncMock(return_value=frames), load_characters=AsyncMock(return_value={}),
                            load_backgrounds=AsyncMock(return_value={}), save_artifact=Mock(return_value=tmp_path / "report.json"),
                            write_scene_attrs=AsyncMock(side_effect=write_attrs))
    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock())
    monkeypatch.setattr(prompts, "apply", apply)
    monkeypatch.setattr(prompts.image_prompts_v2, "build_project", build)
    monkeypatch.setattr(prompts.image_prompts_v2, "fingerprint_sources", fingerprint)
    monkeypatch.setattr(nodes, "_read_master", lambda *args: "template")
    return SimpleNamespace(frames=frames, apply=apply, session=session, compile_sources=compile_sources,
                           fingerprint_sources=fingerprint_sources, project=SimpleNamespace(id=4, data_dir=tmp_path))


async def test_prompt_scene1_compiles_fingerprints_and_publishes_only_scene1(prompt_runtime):
    r = prompt_runtime
    others = copy.deepcopy([(f.attrs, f.image_prompt) for f in r.frames[1:]])
    await prompts.run_prompts_v2(r.session, r.project, node_key="prompts_v2", scene_numbers=[1])
    assert r.compile_sources == [[1]]
    assert r.fingerprint_sources == [[1]]
    assert [(f.attrs, f.image_prompt) for f in r.frames[1:]] == others
    assert r.frames[0].image_prompt == "Compiled scene 1"
    r.apply.write_scene_attrs.assert_awaited_once()
    assert r.apply.write_scene_attrs.await_args.args[2] == "uuid1"
    report = r.apply.save_artifact.call_args.args[3]
    assert list(report["previous"]) == ["uuid1"]
    # Partial locking must not lock every project's scene row.
    frame_lock = str(r.session.execute.await_args_list[0].args[0])
    assert "uuid IN" in frame_lock


async def test_prompt_default_scope_still_publishes_all_scenes(prompt_runtime):
    r = prompt_runtime
    await prompts.run_prompts_v2(r.session, r.project, node_key="prompts_v2")
    assert r.compile_sources == [list(range(1, 19))]
    assert r.fingerprint_sources == [list(range(1, 19))]
    assert r.apply.write_scene_attrs.await_count == 18


async def test_selected_scene_disappears_before_publish_rolls_back_without_frame_write(prompt_runtime):
    r = prompt_runtime
    r.apply.load_scenes.side_effect = [r.frames, r.frames[1:]]
    with pytest.raises(ValueError):
        await prompts.run_prompts_v2(r.session, r.project, node_key="prompts_v2", scene_numbers=[1])
    r.apply.write_scene_attrs.assert_not_awaited()
    r.session.commit.assert_not_awaited()
    r.session.rollback.assert_awaited_once()


@pytest.mark.parametrize("scope", [[], [0], [True], [1, 1], [99], [1, 99], "1"])
async def test_bad_prompt_scope_has_no_compile_artifact_or_write(prompt_runtime, scope):
    r = prompt_runtime
    with pytest.raises(ValueError):
        await prompts.run_prompts_v2(r.session, r.project, node_key="prompts_v2", scene_numbers=scope)
    assert r.compile_sources == []
    r.apply.save_artifact.assert_not_called()
    r.apply.write_scene_attrs.assert_not_awaited()
    r.session.execute.assert_not_awaited()
    r.session.commit.assert_not_awaited()
