"""Lit location and lit frame nodes: isolation, provenance, reuse, invalidation."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.plan_cinema import light_images, location_lights

CFG = {"model_slug": "test", "aspect_slug": "9:16", "resolution_slug": "2K", "quality_slug": None}


def _bytes(seed: int) -> bytes:
    return b"\x89PNG" + bytes([seed % 251]) * 400


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _project(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(id=1, data_dir=tmp_path, meta={"img_streams": 1}, topic="")


def _write_plan(tmp_path: Path) -> None:
    payload = {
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
    (tmp_path / "spatial-layout-v1.json").write_text(json.dumps(payload), encoding="utf-8")


def _profiles(tmp_path: Path) -> None:
    store = {
        "loc_a": location_lights.make_profile(
            "loc_a", {"lighting": "warm hall light", "effects": "dust"}, source_key="a1"
        ),
        "loc_b": location_lights.make_profile(
            "loc_b", {"lighting": "cold daylight", "effects": ""}, source_key="b1"
        ),
    }
    location_lights.save_profiles(
        SimpleNamespace(data_dir=tmp_path),
        {"version": 1, "updated_at": "now", "locations": store},
    )


def _base_locations(tmp_path: Path) -> tuple[list[dict], dict[str, Path]]:
    files = {
        "loc_a": tmp_path / "base-a.png",
        "loc_b": tmp_path / "base-b.png",
    }
    for index, path in enumerate(files.values()):
        path.write_bytes(_bytes(index + 1))
    cards = [
        {
            "code": "loc_a",
            "location_id": "loc_a",
            "name": "Hall",
            "path": str(files["loc_a"]),
            "sha256": _sha(files["loc_a"]),
            "preview_url": "/base-a",
            "dimensions": [9, 16],
        },
        {
            "code": "loc_b",
            "location_id": "loc_b",
            "name": "Yard",
            "path": str(files["loc_b"]),
            "sha256": _sha(files["loc_b"]),
            "preview_url": "/base-b",
            "dimensions": [9, 16],
        },
    ]
    return cards, files


def _fake_generate(calls: list[dict], counter: list[int]):
    async def generate(_project, *, prompt, out_path, refs, cfg):
        counter[0] += 1
        calls.append({"prompt": prompt, "out": out_path, "refs": list(refs), "cfg": cfg})
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(_bytes(counter[0]) + out_path.name.encode())
        return {
            "dimensions": [9, 16],
            "image_sha256": _sha(out_path),
            "size": out_path.stat().st_size,
        }

    return generate


@pytest.mark.asyncio
async def test_location_light_uses_base_ref_and_reuses_without_paying(tmp_path, monkeypatch):
    _write_plan(tmp_path)
    _profiles(tmp_path)
    project = _project(tmp_path)
    cards, files = _base_locations(tmp_path)
    before = {key: path.read_bytes() for key, path in files.items()}
    calls: list[dict] = []

    async def fake_cards(_session, _project):
        return cards

    monkeypatch.setattr(light_images, "location_cards", fake_cards)
    monkeypatch.setattr(light_images, "_generate", _fake_generate(calls, [0]))
    monkeypatch.setattr(light_images, "_model_settings", lambda *a, **k: CFG)

    progress: list[tuple[int, int]] = []

    async def on_progress(done: int, total: int) -> None:
        progress.append((done, total))

    result = await light_images.render_locations_light(
        None, project, node_key="n_locations_light", on_progress=on_progress
    )
    assert result == {"generated": 2, "reused": 0, "total": 2}
    assert progress[0] == (0, 2)
    assert progress[-1] == (2, 2)
    assert {done for done, _total in progress} == {0, 1, 2}
    assert len(calls) == 2
    assert {call["refs"][0].name for call in calls} == {"base-a.png", "base-b.png"}
    assert all("EXACTLY TWO horizontal views" in call["prompt"] for call in calls)
    assert all("authoritative override" in call["prompt"].lower() for call in calls)
    assert all("bold cinematic relighting pass" in call["prompt"].lower() for call in calls)
    assert all("unmistakably at first glance" in call["prompt"].lower() for call in calls)
    assert all("both stacked views" in call["prompt"].lower() for call in calls)
    assert all("do not add new light-source objects" in call["prompt"].lower() for call in calls)
    assert all("no overdarkening" in call["prompt"].lower() for call in calls)
    assert all("enhance existing surface texture" in call["prompt"].lower() for call in calls)
    assert {key: path.read_bytes() for key, path in files.items()} == before
    manifests = light_images._read_manifests(project, light_images.LOCATIONS_SUBDIR)
    assert len(manifests) == 2
    assert all(row["image_path"] and row["profile_sha"] for row in manifests)

    calls.clear()
    again = await light_images.render_locations_light(
        None, project, node_key="n_locations_light"
    )
    assert again == {"generated": 0, "reused": 2, "total": 2}
    assert calls == []

    gallery = await light_images.location_gallery(None, project)
    assert gallery["ready"] == 2 and gallery["total"] == 2
    assert all(item["preview_url"] for item in gallery["items"])
    assert all(item["prompt"] for item in gallery["items"])


@pytest.mark.asyncio
async def test_location_light_runs_parallel_up_to_img_streams(tmp_path, monkeypatch):
    _write_plan(tmp_path)
    _profiles(tmp_path)
    project = _project(tmp_path)
    project.meta["img_streams"] = 2
    cards, _files = _base_locations(tmp_path)
    started = asyncio.Event()
    active = peak = 0

    async def fake_generate(_project, *, prompt, out_path, refs, cfg):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active >= 2:
            started.set()
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
        finally:
            active -= 1
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(_bytes(active + 3) + out_path.name.encode())
        return {
            "dimensions": [9, 16],
            "image_sha256": _sha(out_path),
            "size": out_path.stat().st_size,
        }

    async def fake_cards(_session, _project):
        return cards

    monkeypatch.setattr(light_images, "location_cards", fake_cards)
    monkeypatch.setattr(light_images, "_generate", fake_generate)
    monkeypatch.setattr(light_images, "_model_settings", lambda *a, **k: CFG)

    result = await light_images.render_locations_light(
        None, project, node_key="n_locations_light"
    )

    assert result == {"generated": 2, "reused": 0, "total": 2}
    assert peak == 2


@pytest.mark.asyncio
async def test_force_location_and_profile_change_invalidate_dependent_frames(
    tmp_path, monkeypatch
):
    _write_plan(tmp_path)
    _profiles(tmp_path)
    project = _project(tmp_path)
    cards, _files = _base_locations(tmp_path)
    base_frames = {
        "S1-K1": tmp_path / "S1-K1.png",
        "S2-K1": tmp_path / "S2-K1.png",
    }
    base_frames["S1-K1"].write_bytes(_bytes(21))
    base_frames["S2-K1"].write_bytes(_bytes(22))

    async def fake_cards(_session, _project):
        return cards

    async def fake_frame_cards(_session, _project):
        return [
            {
                "shot_id": "S1-K1",
                "frame_number": 1,
                "location_id": "loc_a",
                "base_path": str(base_frames["S1-K1"]),
                "base_sha256": _sha(base_frames["S1-K1"]),
                "base_preview_url": "/frame-1",
                "base_dimensions": None,
            },
            {
                "shot_id": "S2-K1",
                "frame_number": 2,
                "location_id": "loc_b",
                "base_path": str(base_frames["S2-K1"]),
                "base_sha256": _sha(base_frames["S2-K1"]),
                "base_preview_url": "/frame-2",
                "base_dimensions": None,
            },
        ]

    calls: dict[str, list[dict]] = {"locations": [], "frames": []}
    counter = [0]

    async def fake_generate(_project, *, prompt, out_path, refs, cfg):
        counter[0] += 1
        calls[out_path.parent.name].append(
            {"prompt": prompt, "out": out_path, "refs": list(refs), "cfg": cfg}
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(_bytes(counter[0]) + out_path.name.encode())
        return {
            "dimensions": [9, 16],
            "image_sha256": _sha(out_path),
            "size": out_path.stat().st_size,
        }

    monkeypatch.setattr(light_images, "location_cards", fake_cards)
    monkeypatch.setattr(light_images, "frame_cards", fake_frame_cards)
    monkeypatch.setattr(light_images, "_generate", fake_generate)
    monkeypatch.setattr(light_images, "_model_settings", lambda *a, **k: CFG)

    await light_images.render_locations_light(None, project, node_key="n_locations_light")
    calls["locations"].clear()

    frame_progress: list[tuple[int, int]] = []

    async def on_frame_progress(done: int, total: int) -> None:
        frame_progress.append((done, total))

    result = await light_images.render_frames_light(
        None, project, node_key="n_images_light", on_progress=on_frame_progress
    )
    assert result == {"generated": 2, "reused": 0, "total": 2}
    assert frame_progress[0] == (0, 2)
    assert frame_progress[-1] == (2, 2)
    assert len(calls["frames"]) == 2
    for call in calls["frames"]:
        assert len(call["refs"]) == 2
        assert call["refs"][0].name in {"S1-K1.png", "S2-K1.png"}
        assert "ATTACHED IMAGE 2 is the location reference" in call["prompt"]
        assert "Do not" in call["prompt"]

    frame_gallery = await light_images.frame_gallery(None, project)
    assert frame_gallery["ready"] == 2
    calls["frames"].clear()

    # Force-regenerating one location produces a new reference hash; its frame is stale.
    await light_images.regenerate_location_light(
        None, project, code="loc_a", node_key="n_locations_light"
    )
    assert len(calls["locations"]) == 1
    frame_gallery = await light_images.frame_gallery(None, project)
    states = {item["shot_id"]: item["state"] for item in frame_gallery["items"]}
    assert states == {"S1-K1": "stale", "S2-K1": "ready"}

    calls["frames"].clear()
    result = await light_images.render_frames_light(None, project, node_key="n_images_light")
    assert result == {"generated": 1, "reused": 1, "total": 2}
    assert len(calls["frames"]) == 1
    assert calls["frames"][0]["refs"][0].name == "S1-K1.png"
    calls["frames"].clear()

    # Changing one profile invalidates its location and its frame again.
    store = location_lights.load_profiles(project)
    store["locations"]["loc_a"] = location_lights.make_profile(
        "loc_a",
        {"lighting": "flickering orange practicals", "effects": "smoke"},
        source_key="a2",
        previous=store["locations"]["loc_a"],
    )
    location_lights.save_profiles(project, store)
    calls["locations"].clear()
    result = await light_images.render_locations_light(
        None, project, node_key="n_locations_light"
    )
    assert result == {"generated": 1, "reused": 1, "total": 2}
    assert len(calls["locations"]) == 1
    gallery = await light_images.location_gallery(None, project)
    by_code = {item["code"]: item for item in gallery["items"]}
    assert by_code["loc_a"]["state"] == "ready"
    assert by_code["loc_a"]["profile"]["revision"] == 2
    frames = await light_images.frame_gallery(None, project)
    by_shot = {item["shot_id"]: item for item in frames["items"]}
    assert by_shot["S1-K1"]["state"] == "stale"
    assert by_shot["S2-K1"]["state"] == "ready"

    # Base frames were never modified by the light pass.
    assert base_frames["S1-K1"].read_bytes() == _bytes(21)
    assert base_frames["S2-K1"].read_bytes() == _bytes(22)


@pytest.mark.asyncio
async def test_missing_profile_fails_location_node(tmp_path, monkeypatch):
    _write_plan(tmp_path)
    project = _project(tmp_path)
    cards, _files = _base_locations(tmp_path)

    async def fake_cards(_session, _project):
        return cards

    monkeypatch.setattr(light_images, "location_cards", fake_cards)
    monkeypatch.setattr(light_images, "_model_settings", lambda *a, **k: CFG)
    with pytest.raises(light_images.LightImageError, match="Не освещены локации"):
        await light_images.render_locations_light(None, project, node_key="n_locations_light")
