"""Lighting/effects profile node: one profile per location, cache by source."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.node_progress import finish_progress, progress_path, track_node_progress
from app.services.plan_cinema import location_lights, nodes


def _plan() -> dict:
    return {
        "source_key": "src",
        "plan": {
            "locations": {
                "loc_a": {"id": "loc_a", "revision": 1, "description": "A dark hall."},
                "loc_b": {"id": "loc_b", "revision": 1, "description": "A bright yard."},
            },
            "scenes": {
                "1": {"location_id": "loc_a", "initial_state": {}},
                "2": {"location_id": "loc_b", "initial_state": {}},
            },
        },
    }


def _project(tmp_path: Path) -> SimpleNamespace:
    (tmp_path / "spatial-layout-v1.json").write_text(json.dumps(_plan()), encoding="utf-8")
    return SimpleNamespace(id=1, data_dir=tmp_path, meta={}, topic="")


def test_normalize_profile_output_and_lengths():
    assert location_lights.normalize_profile_output(
        {"lighting": "  soft key light  ", "effects": "  low haze "}
    ) == {"lighting": "soft key light", "effects": "low haze"}
    assert location_lights.normalize_profile_output(
        {"lighting": "soft key light", "effects": ""}
    )["effects"] == ""
    with pytest.raises(ValueError, match="lighting"):
        location_lights.normalize_profile_output({"lighting": "", "effects": ""})
    with pytest.raises(ValueError, match="lighting"):
        location_lights.normalize_profile_output({"effects": ""})
    with pytest.raises(ValueError, match="строк"):
        location_lights.normalize_profile_output({"lighting": 3, "effects": ""})
    with pytest.raises(ValueError, match="длиннее"):
        location_lights.normalize_profile_output(
            {"lighting": "x" * (location_lights.MAX_LIGHTING_CHARS + 1), "effects": ""}
        )


def test_make_profile_revision_only_moves_on_content_change():
    first = location_lights.make_profile(
        "loc_a", {"lighting": "warm", "effects": "dust"}, source_key="s1"
    )
    same = location_lights.make_profile(
        "loc_a", {"lighting": "warm", "effects": "dust"}, source_key="s2", previous=first
    )
    changed = location_lights.make_profile(
        "loc_a", {"lighting": "cold", "effects": "dust"}, source_key="s2", previous=same
    )
    assert first["revision"] == 1
    assert same["revision"] == 1
    assert same["profile_sha"] == first["profile_sha"]
    assert same["source_key"] == "s2"
    assert changed["revision"] == 2
    assert changed["profile_sha"] != first["profile_sha"]
    assert "authoritative override" in changed["prompt"].lower()
    assert "bold cinematic relighting" in changed["prompt"].lower()
    assert "hard lock" in changed["prompt"].lower()
    assert "enhance existing surface texture" in changed["prompt"].lower()


def test_save_load_roundtrip_and_projection(tmp_path):
    project = _project(tmp_path)
    row = location_lights.make_profile(
        "loc_a", {"lighting": "warm", "effects": "haze"}, source_key="s"
    )
    location_lights.save_profiles(
        project, {"version": 1, "updated_at": "now", "locations": {"loc_a": row}}
    )
    loaded = location_lights.load_profiles(project)
    assert loaded["locations"]["loc_a"]["lighting"] == "warm"
    view = location_lights.light_effects_view(loaded)
    assert view["count"] == 1
    assert view["locations"][0]["effects"] == "haze"
    assert location_lights.profile_for(loaded, "loc_a")["revision"] == 1
    assert location_lights.profile_for(loaded, "missing") is None


def test_source_key_changes_with_passport_scenes_and_prompt():
    base = location_lights.source_key(
        location_id="a", passport={"description": "x"}, scenes=[{"номер": 1}], master="m"
    )
    changed_passport = location_lights.source_key(
        location_id="a", passport={"description": "y"}, scenes=[{"номер": 1}], master="m"
    )
    changed_scene = location_lights.source_key(
        location_id="a", passport={"description": "x"}, scenes=[{"номер": 1, "логика": {"x": 1}}], master="m"
    )
    changed_master = location_lights.source_key(
        location_id="a", passport={"description": "x"}, scenes=[{"номер": 1}], master="m2"
    )
    assert len({base, changed_passport, changed_scene, changed_master}) == 4


@pytest.mark.asyncio
async def test_handler_writes_one_profile_per_location_and_caches(tmp_path, monkeypatch):
    project = _project(tmp_path)
    frames = [
        SimpleNamespace(number=1, attrs={"место": "hall", "логика_сцены": {"x": 1}}),
        SimpleNamespace(number=2, attrs={"место": "yard"}),
    ]

    async def fake_scenes(_session, _project):
        return frames

    calls: list[str] = []

    async def fake_ask(_project, _key, prompt, _accompanying):
        calls.append(prompt)
        return {"lighting": "soft light", "effects": "low dust"}

    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "LOC={{ЛОКАЦИЯ}} SCENES={{СЦЕНЫ}}")
    monkeypatch.setattr(nodes, "_ask_json", fake_ask)
    monkeypatch.setattr("app.services.plan_cinema.apply.load_scenes", fake_scenes)

    result = await nodes._run_light(None, project, node_key="n_excel_gpt_pk_light")
    assert "2 локаций" in result.reply_text
    assert result.output_paths and all(isinstance(path, Path) for path in result.output_paths)
    assert len(calls) == 2
    store = location_lights.load_profiles(project)
    assert set(store["locations"]) == {"loc_a", "loc_b"}
    assert all(row["lighting"] == "soft light" for row in store["locations"].values())

    calls.clear()
    second = await nodes._run_light(None, project, node_key="n_excel_gpt_pk_light")
    assert calls == []
    assert "из кэша 2" in second.reply_text
    assert second.output_paths and all(isinstance(path, Path) for path in second.output_paths)


@pytest.mark.asyncio
async def test_invalidate_sources_makes_restart_reask_every_location(tmp_path, monkeypatch):
    project = _project(tmp_path)
    frames = [
        SimpleNamespace(number=1, attrs={"место": "hall"}),
        SimpleNamespace(number=2, attrs={"место": "yard"}),
    ]

    async def fake_scenes(_session, _project):
        return frames

    calls: list[int] = []
    answer_no = [0]

    async def fake_ask(_project, _key, _prompt, _accompanying):
        answer_no[0] += 1
        calls.append(1)
        return {"lighting": f"light {answer_no[0]}", "effects": "dust"}

    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "LOC={{ЛОКАЦИЯ}} SCENES={{СЦЕНЫ}}")
    monkeypatch.setattr(nodes, "_ask_json", fake_ask)
    monkeypatch.setattr("app.services.plan_cinema.apply.load_scenes", fake_scenes)

    await nodes._run_light(None, project, node_key="n_excel_gpt_pk_light")
    assert len(calls) == 2
    first = location_lights.load_profiles(project)
    assert all(row.get("source_key") for row in first["locations"].values())
    assert all(row["revision"] == 1 for row in first["locations"].values())

    assert location_lights.invalidate_source_keys(project) == 2
    invalidated = location_lights.load_profiles(project)
    assert all("source_key" not in row for row in invalidated["locations"].values())

    calls.clear()
    second = await nodes._run_light(None, project, node_key="n_excel_gpt_pk_light")
    assert len(calls) == 2
    refreshed = location_lights.load_profiles(project)
    assert all(row.get("source_key") for row in refreshed["locations"].values())
    assert all(row["revision"] == 2 for row in refreshed["locations"].values())
    assert "пересчитано 2" in second.reply_text


@pytest.mark.asyncio
async def test_handler_recomputes_only_changed_location(tmp_path, monkeypatch):
    project = _project(tmp_path)
    frames = [
        SimpleNamespace(number=1, attrs={"место": "hall"}),
        SimpleNamespace(number=2, attrs={"место": "yard"}),
    ]

    async def fake_scenes(_session, _project):
        return frames

    calls: list[str] = []

    async def fake_ask(_project, _key, prompt, _accompanying):
        calls.append(prompt)
        return {"lighting": "soft light", "effects": "low dust"}

    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "LOC={{ЛОКАЦИЯ}} SCENES={{СЦЕНЫ}}")
    monkeypatch.setattr(nodes, "_ask_json", fake_ask)
    monkeypatch.setattr("app.services.plan_cinema.apply.load_scenes", fake_scenes)
    await nodes._run_light(None, project, node_key="n_excel_gpt_pk_light")
    before = location_lights.load_profiles(project)

    plan_path = tmp_path / "spatial-layout-v1.json"
    payload = json.loads(plan_path.read_text(encoding="utf-8"))
    payload["plan"]["locations"]["loc_a"]["description"] = "A newly repainted hall."
    plan_path.write_text(json.dumps(payload), encoding="utf-8")

    calls.clear()
    result = await nodes._run_light(None, project, node_key="n_excel_gpt_pk_light")
    assert len(calls) == 1
    assert "пересчитано 1" in result.reply_text
    store = location_lights.load_profiles(project)
    assert store["locations"]["loc_a"]["source_key"] != before["locations"]["loc_a"]["source_key"]
    assert store["locations"]["loc_b"]["source_key"] == before["locations"]["loc_b"]["source_key"]
    # Same model answer for the changed passport → same light content and revision.
    assert store["locations"]["loc_a"]["revision"] == 1


@pytest.mark.asyncio
async def test_handler_reports_one_progress_unit_per_location(tmp_path, monkeypatch):
    project = _project(tmp_path)
    frames = [
        SimpleNamespace(number=1, attrs={"место": "hall"}),
        SimpleNamespace(number=2, attrs={"место": "yard"}),
    ]

    async def fake_scenes(_session, _project):
        return frames

    async def fake_ask(_project, _key, _prompt, _accompanying):
        return {"lighting": "soft light", "effects": "low dust"}

    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "LOC={{ЛОКАЦИЯ}} SCENES={{СЦЕНЫ}}")
    monkeypatch.setattr(nodes, "_ask_json", fake_ask)
    monkeypatch.setattr("app.services.plan_cinema.apply.load_scenes", fake_scenes)

    scope = (1, "2026-12-30T20:00:00")
    with track_node_progress(project, "n_excel_gpt_pk_light", scope=scope) as tracker:
        await nodes._run_light(None, project, node_key="n_excel_gpt_pk_light")
        finish_progress(tracker)

    progress = json.loads(progress_path(project, "n_excel_gpt_pk_light").read_text(encoding="utf-8"))
    assert progress["total"] == 2
    assert progress["done"] == 2
    assert progress["progress"] == 100
    assert set(progress["fractions"]) == {"loc_a", "loc_b"}


@pytest.mark.asyncio
async def test_stop_keeps_already_saved_location_profiles(tmp_path, monkeypatch):
    project = _project(tmp_path)
    frames = [
        SimpleNamespace(number=1, attrs={"место": "hall"}),
        SimpleNamespace(number=2, attrs={"место": "yard"}),
    ]

    async def fake_scenes(_session, _project):
        return frames

    release = asyncio.Event()
    waiting = asyncio.Event()
    cancelled = asyncio.Event()

    async def fake_ask(_project, _key, prompt, _accompanying):
        # One location hangs like a non-returned request; the other completes
        # and must already be on disk before the user presses Stop.
        if "loc_b" in prompt:
            waiting.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return {"lighting": "soft light", "effects": "low dust"}

    monkeypatch.setattr(nodes, "_read_master", lambda *a, **k: "LOC={{ЛОКАЦИЯ}} SCENES={{СЦЕНЫ}}")
    monkeypatch.setattr(nodes, "_ask_json", fake_ask)
    monkeypatch.setattr("app.services.plan_cinema.apply.load_scenes", fake_scenes)

    path = location_lights.profiles_path(project)
    scope = (1, "2026-12-30T20:00:00")
    with track_node_progress(project, "n_excel_gpt_pk_light", scope=scope):
        task = asyncio.create_task(
            nodes._run_light(None, project, node_key="n_excel_gpt_pk_light")
        )
        try:
            await asyncio.wait_for(waiting.wait(), timeout=1.0)
            for _ in range(200):
                if path.is_file():
                    saved = json.loads(path.read_text(encoding="utf-8"))
                    if "loc_a" in saved.get("locations", {}):
                        break
                await asyncio.sleep(0.005)
            else:
                pytest.fail("loc_a profile was not saved before the stop")

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert cancelled.is_set()
        finally:
            release.set()
            await asyncio.sleep(0.05)

    saved = location_lights.load_profiles(project)
    assert set(saved["locations"]) == {"loc_a"}
    progress = json.loads(progress_path(project, "n_excel_gpt_pk_light").read_text(encoding="utf-8"))
    assert progress["total"] == 2
    assert progress["done"] == 1
    assert progress["fractions"] == {"loc_a": 1.0}
