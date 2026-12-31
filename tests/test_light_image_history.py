"""История и выбор прошлых версий в нодах света."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.plan_cinema import light_images, location_lights


def _bytes(seed: int) -> bytes:
    return b"\x89PNG" + bytes([seed % 251]) * 400


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _project(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(id=1, data_dir=tmp_path, meta={}, topic="")


def _base_card(tmp_path: Path) -> dict:
    path = tmp_path / "base.png"
    path.write_bytes(_bytes(9))
    return {
        "code": "loc_a",
        "location_id": "loc_a",
        "name": "Hall",
        "path": str(path),
        "sha256": _sha(path),
        "preview_url": "/base",
        "dimensions": [9, 16],
    }


def _profile(tmp_path: Path) -> dict:
    profile = location_lights.make_profile(
        "loc_a", {"lighting": "warm hall light", "effects": "dust"}, source_key="a1"
    )
    location_lights.save_profiles(
        SimpleNamespace(data_dir=tmp_path),
        {"version": 1, "updated_at": "now", "locations": {"loc_a": profile}},
    )
    return profile


def _write_manifest(
    project: SimpleNamespace,
    sub: str,
    *,
    name: str,
    payload: dict,
    stamp: int,
) -> Path:
    root = Path(project.data_dir) / "light_nodes" / sub
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / f"{name}.json"
    manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.utime(manifest, ns=(stamp, stamp))
    return manifest


def _location_manifest(
    project: SimpleNamespace, card: dict, profile: dict, *, name: str, seed: int, stamp: int
) -> dict:
    root = Path(project.data_dir) / "light_nodes" / "locations"
    image = root / f"{name}.png"
    root.mkdir(parents=True, exist_ok=True)
    image.write_bytes(_bytes(seed))
    payload = {
        "kind": "locations_light",
        "location_code": card["code"],
        "location_id": card["location_id"],
        "location_name": card["name"],
        "base_path": card["path"],
        "base_sha256": card["sha256"],
        "profile_sha": profile["profile_sha"],
        "profile_revision": profile["revision"],
        "prompt": "light prompt",
        "image_path": str(image),
        "image_sha256": _sha(image),
        "dimensions": [9, 16],
        "created_at": f"2026-12-30T10:00:0{seed}+00:00",
    }
    _write_manifest(project, "locations", name=name, payload=payload, stamp=stamp)
    return payload


def _frame_card(tmp_path: Path, location: dict) -> dict:
    path = tmp_path / "frame.png"
    path.write_bytes(_bytes(11))
    return {
        "shot_id": "S1-K1",
        "frame_number": 1,
        "location_id": location["location_id"],
        "name": location["name"],
        "base_path": str(path),
        "base_preview_url": "/frame",
        "base_sha256": _sha(path),
    }


def _frame_manifest(
    project: SimpleNamespace,
    frame: dict,
    lit: dict,
    profile: dict,
    *,
    name: str,
    seed: int,
    stamp: int,
) -> dict:
    root = Path(project.data_dir) / "light_nodes" / "frames"
    image = root / f"{name}.png"
    root.mkdir(parents=True, exist_ok=True)
    image.write_bytes(_bytes(seed))
    payload = {
        "kind": "images_light",
        "shot_id": frame["shot_id"],
        "frame_number": frame["frame_number"],
        "location_id": frame["location_id"],
        "base_path": frame["base_path"],
        "base_frame_sha256": frame["base_sha256"],
        "lit_location_path": lit["image_path"],
        "lit_location_sha256": lit["image_sha256"],
        "profile_sha": profile["profile_sha"],
        "profile_revision": profile["revision"],
        "prompt": "frame light prompt",
        "image_path": str(image),
        "image_sha256": _sha(image),
        "dimensions": [9, 16],
        "created_at": f"2026-12-30T10:00:0{seed}+00:00",
    }
    _write_manifest(project, "frames", name=name, payload=payload, stamp=stamp)
    return payload


@pytest.mark.asyncio
async def test_light_location_history_keeps_all_versions_and_selects_older(tmp_path, monkeypatch):
    project = _project(tmp_path)
    card = _base_card(tmp_path)
    profile = _profile(tmp_path)
    older = _location_manifest(project, card, profile, name="loc-old", seed=1, stamp=1_000_000_000)
    newer = _location_manifest(project, card, profile, name="loc-new", seed=2, stamp=2_000_000_000)

    async def fake_cards(_session, _project):
        return [card]

    monkeypatch.setattr(light_images, "location_cards", fake_cards)
    gallery = await light_images.location_gallery(None, project)
    item = gallery["items"][0]
    assert item["version_count"] == 2
    assert [row["image_path"] for row in item["versions"]] == [
        newer["image_path"],
        older["image_path"],
    ]
    assert item["image_path"] == newer["image_path"]
    assert item["versions"][0]["active"] is True

    await light_images.select_light_version(
        project,
        sub=light_images.LOCATIONS_SUBDIR,
        unit_key=card["code"],
        image_path=older["image_path"],
        image_sha256=older["image_sha256"],
    )
    gallery = await light_images.location_gallery(None, project)
    item = gallery["items"][0]
    active = next(row for row in item["versions"] if row["active"])
    assert active["image_path"] == older["image_path"]
    assert active["selected"] is True
    assert item["selected"] is True
    assert item["image_sha256"] == older["image_sha256"]
    assert item["state"] == "ready"


@pytest.mark.asyncio
async def test_light_frame_history_and_location_choice_drive_frame_context(tmp_path, monkeypatch):
    project = _project(tmp_path)
    location = _base_card(tmp_path)
    profile = _profile(tmp_path)
    older_location = _location_manifest(
        project, location, profile, name="loc-old", seed=3, stamp=1_000_000_000
    )
    _location_manifest(project, location, profile, name="loc-new", seed=4, stamp=2_000_000_000)
    frame = _frame_card(tmp_path, location)
    older_frame = _frame_manifest(project, frame, older_location, profile, name="frm-old", seed=5, stamp=1_000_000_000)
    newer_frame = _frame_manifest(project, frame, older_location, profile, name="frm-new", seed=6, stamp=2_000_000_000)

    async def fake_locations(_session, _project):
        return [location]

    async def fake_frames(_session, _project):
        return [frame]

    monkeypatch.setattr(light_images, "location_cards", fake_locations)
    monkeypatch.setattr(light_images, "frame_cards", fake_frames)

    await light_images.select_light_version(
        project,
        sub=light_images.LOCATIONS_SUBDIR,
        unit_key=location["code"],
        image_path=older_location["image_path"],
        image_sha256=older_location["image_sha256"],
    )
    gallery = await light_images.frame_gallery(None, project)
    item = gallery["items"][0]
    assert item["location_light_sha256"] == older_location["image_sha256"]
    assert item["version_count"] == 2
    assert item["image_path"] == newer_frame["image_path"]

    await light_images.select_light_version(
        project,
        sub=light_images.FRAMES_SUBDIR,
        unit_key=frame["shot_id"],
        image_path=older_frame["image_path"],
        image_sha256=older_frame["image_sha256"],
    )
    gallery = await light_images.frame_gallery(None, project)
    item = gallery["items"][0]
    active = next(row for row in item["versions"] if row["active"])
    assert active["image_path"] == older_frame["image_path"]
    assert item["state"] == "ready"

    light_images._LIT_LOCATION_CACHE.clear()
    lit, _profiled = light_images.current_lit_locations(project)
    assert lit["loc_a"] == Path(older_location["image_path"])


@pytest.mark.asyncio
async def test_light_selection_rejects_foreign_file(tmp_path):
    project = _project(tmp_path)
    card = _base_card(tmp_path)
    profile = _profile(tmp_path)
    _location_manifest(project, card, profile, name="loc-old", seed=1, stamp=1_000_000_000)
    outside = tmp_path / "outside.png"
    outside.write_bytes(_bytes(42))

    with pytest.raises(light_images.LightImageError):
        await light_images.select_light_version(
            project,
            sub=light_images.LOCATIONS_SUBDIR,
            unit_key=card["code"],
            image_path=str(outside),
        )
