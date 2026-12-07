"""Locations-node acceptance on temporary DB/files and mocked HTTP transport only."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.bots import pay52_images
from app.bots.outsee import GenerationResult
from app.models import Artifact, Base, Entity, Project, ProjectStatus
from app.orchestrator.steps import generate_locations
from app.services.plan_cinema import background_reference as reference
from app.services.plan_cinema import backgrounds_render
from app.services.plan_cinema import locations_render as locations
from app.services.step_cancel import StepCancelledError
from app.services.step_data_guard import ready_status_confirmed_by_data
from app.web.routers import location_images


def png(size: tuple[int, int]) -> bytes:
    stream = BytesIO()
    Image.new("RGB", size, "brown").save(stream, format="PNG")
    return stream.getvalue()


@pytest_asyncio.fixture
async def node(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(Project, "data_dir", property(lambda self: tmp_path / "project"))
    monkeypatch.setattr(backgrounds_render, "project_style", lambda project: ("test", "UNCHANGED STYLE", "test"))
    monkeypatch.setattr(pay52_images, "_headers", lambda **kwargs: {})
    async with factory() as session:
        project = Project(slug="offline-locations", topic="test", hero_mode="full_auto",
            status=ProjectStatus.enrich_1_ready, image_generator="gpt_image_2", aspect_ratio="3_2",
            image_resolution="2k", image_quality="medium", meta={"auto_mode": False, "canvas_graph": {
                "nodes": [
                    {"id": "n_locations", "type": "locations", "data": {"modelId": "gpt-image-2.6-sunburst",
                        "aspectRatio": "16:9", "imageResolution": "2K", "imageQuality": "high"}},
                    {"id": "n_backgrounds", "type": "backgrounds", "data": {"modelId": "gpt-image-2.6-sunburst",
                        "aspectRatio": "3:2", "imageResolution": "1K", "imageQuality": "low"}},
                ], "edges": []}})
        session.add(project)
        await session.flush()
        accepted = {}
        rows = []
        counts = [14, 11, 2, 11, 3, 7, 9, 11, 12, 6, 7, 14]
        for index, count in enumerate(counts, 16):
            code = f"f{index}"
            location_id = f"accepted-location-{index}"
            attrs = {"background_plan_version": 2, "location_id": location_id, "source_key": f"accepted-{index}",
                "location_topdown_required": False, "место": f"Location {index}", "промт": f"CANONICAL ROOM {index}",
                "виды": [{"id": f"v{i:02d}", "промт": f"ACCEPTED CAMERA {index}-{i}"} for i in range(count)]}
            accepted[code] = attrs
            session.add(Entity(project_id=project.id, type="background", code=code, name=attrs["место"], attrs=attrs))
            rows.append({"фон": code, "location_id": location_id, "source_key": attrs["source_key"],
                "паспорт": {"id": location_id, "description": f"Fixed room {index}; table and four chairs."},
                "result": {"локация": {"промт": attrs["промт"]}, "виды": attrs["виды"]}})
        await session.commit()
        source = project.data_dir / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json"
        source.parent.mkdir(parents=True)
        source.write_text(json.dumps({"локации": rows}), encoding="utf-8")
        yield SimpleNamespace(session=session, project=project, accepted=copy.deepcopy(accepted), source=source,
                              source_bytes=source.read_bytes(), factory=factory)
    await engine.dispose()


def mock_transport(monkeypatch, *, reject_codes: set[str] | None = None, wrong_size=False, cancel_first=False):
    calls = []
    cache = {}
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            if cancel_first:
                raise StepCancelledError("mocked cancellation during the first provider POST")
            payload = kwargs["json"]
            if reject_codes and any(f'"id":"accepted-location-{code}"' in payload["prompt"] for code in reject_codes):
                return httpx.Response(400, text="provider refused this location")
            size = (1024, 1024) if wrong_size else tuple(map(int, payload["size"].split("x")))
            if size not in cache:
                cache[size] = base64.b64encode(png(size)).decode()
            return httpx.Response(200, json={"model": payload["model"], "quality": payload["quality"],
                "data": [{"b64_json": cache[size]}]})
    monkeypatch.setattr(pay52_images.httpx, "AsyncClient", Client)
    return calls


async def restrict(node, monkeypatch, count=1):
    accepted = await locations.load_locations(node.session, node.project)
    selected = dict(list(accepted.items())[:count])
    monkeypatch.setattr(locations, "load_locations", AsyncMock(return_value=selected))
    return selected


def save_legacy(project, attrs):
    spec = reference.reference_spec(project, attrs)
    path = spec["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    size = tuple(map(int, pay52_images.size_for_aspect(spec["media"]["aspect_slug"],
                       resolution=spec["media"]["resolution_slug"]).split("x")))
    path.write_bytes(png(size))
    record = {key: value for key, value in spec.items() if key not in {"path", "manifest"}}
    record.update(dimensions=list(size), image_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    spec["manifest"].write_text(json.dumps(record), encoding="utf-8")
    return spec


def save_old_appearance_contract(project, attrs, media):
    current = locations.location_spec(project, attrs, media=media)
    prompt = "OLD MATERIAL TOPDOWN: brown wood grain, wool, dark plaster and narrative daylight. " + attrs["location_code"]
    key = hashlib.sha256(prompt.encode()).hexdigest()
    path = current["path"].parent / f"{attrs['location_code']}-{key[:16]}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png((2560, 1440)))
    record = {key: value for key, value in current.items() if key not in {"path", "manifest", "reference_contract"}}
    record.update(version=1, key=key, prompt=prompt, topdown_prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                  style="old selected style", style_block="OLD MATERIAL STYLE", dimensions=[2560, 1440],
                  image_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    manifest = path.with_suffix(".json")
    manifest.write_text(json.dumps(record), encoding="utf-8")
    info = {"key": key, "path": str(path), "manifest": str(manifest), "sha256": record["image_sha256"],
            "passport_sha256": record["passport_sha256"], "source_key": record["source_key"]}
    return info, prompt


@pytest.mark.asyncio
async def test_full_node_twelve_passports_not_31_grids_then_incremental_no_posts(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    before = await location_images.list_location_images(node.project.id, session=node.session)
    assert before["total"] == 12 and before["ready"] == 0 and not calls
    node.project.meta = {**node.project.meta, "locations_retry_run": "a" * 32}
    await generate_locations.run(node.session, node.project)
    assert node.project.status == ProjectStatus.locations_ready
    assert "locations_retry_run" not in node.project.meta
    assert len(calls) == 12
    for url, kwargs in calls:
        payload = kwargs["json"]
        assert url.endswith("/images/generations")
        assert payload["model"] == "gpt-image-2.6-sunburst"
        assert payload["size"] == "1440x2560" and payload["quality"] == "high"
        assert "EXACTLY TWO horizontal frames" in payload["prompt"]
        assert "TWO OPPOSITE VIEWPOINTS" in payload["prompt"]
        assert "real colours, materials, textures" in payload["prompt"]
        assert "STRICT UNTEXTURED" not in payload["prompt"]
        assert "UNCHANGED STYLE" not in payload["prompt"]
        assert "ACCEPTED CAMERA" not in payload["prompt"] and "PANEL 1" not in payload["prompt"]
    after = await location_images.list_location_images(node.project.id, session=node.session)
    assert after["ready"] == after["total"] == 12
    assert all(item["exists"] and item["current_settings_match"] for item in after["items"])
    assert len(list((node.project.data_dir / "backgrounds/topdown").glob("*.png"))) == 12
    entities = (await node.session.execute(select(Entity))).scalars().all()
    assert {entity.code: entity.attrs for entity in entities} == node.accepted
    assert sum(len(entity.attrs["виды"]) for entity in entities) == 107
    assert node.source.read_bytes() == node.source_bytes
    artifacts = (await node.session.execute(select(Artifact))).scalars().all()
    assert len(artifacts) == 12
    assert all(artifact.meta["owner_node_type"] == "locations" and
               artifact.meta["purpose"] == "canonical_location_topdown_sample" for artifact in artifacts)
    assert len(node.project.meta["published_location_references"]) == 12
    await generate_locations.run(node.session, node.project)
    assert len(calls) == 12
    assert await ready_status_confirmed_by_data(node.session, node.project, ProjectStatus.locations_ready)
    first_image = Path(after["items"][0]["path"])
    first_image.write_bytes(b"damaged temporary test PNG")
    assert await ready_status_confirmed_by_data(node.session, node.project, ProjectStatus.locations_ready)
    assert (await locations.gallery(node.session, node.project))["items"][0]["exists"]


@pytest.mark.asyncio
async def test_cancel_before_first_claim_does_not_poison_any_location(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    checked = []
    def cancelled(project_id):
        checked.append(project_id)
        raise StepCancelledError("mocked stop before claim")
    monkeypatch.setattr(locations, "abort_if_cancelled", cancelled)
    node.project.meta = {**node.project.meta, "locations_retry_run": "a" * 32}
    with pytest.raises(StepCancelledError, match="before claim"):
        await generate_locations.run(node.session, node.project)
    assert checked == [node.project.id] and not calls
    root = node.project.data_dir / "backgrounds/topdown"
    assert not list(root.glob("*.attempt.json"))
    assert not list(root.glob("*.png"))
    assert "locations_retry_run" not in node.project.meta
    assert not node.project.meta.get("location_render_failures")
    assert node.project.status == ProjectStatus.enrich_1_ready


@pytest.mark.asyncio
async def test_cancel_in_first_post_stops_remaining_locations_without_claims(node, monkeypatch):
    calls = mock_transport(monkeypatch, cancel_first=True)
    node.project.meta = {**node.project.meta, "locations_retry_run": "a" * 32}
    with pytest.raises(StepCancelledError, match="first provider POST"):
        await generate_locations.run(node.session, node.project)
    assert len(calls) == 1
    root = node.project.data_dir / "backgrounds/topdown"
    claims = list(root.glob("*.attempt.json"))
    assert not claims
    assert not list(root.glob("*.png")) and not list(root.glob("*.part"))
    assert "locations_retry_run" not in node.project.meta
    assert not node.project.meta.get("location_render_failures")
    assert not node.project.meta.get("published_location_references")
    assert node.source.read_bytes() == node.source_bytes
    assert node.project.status == ProjectStatus.enrich_1_ready


@pytest.mark.asyncio
async def test_gallery_shows_old_png_but_selected_new_media_generates_new_variant(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    accepted = await restrict(node, monkeypatch)
    attrs = accepted["f16"]
    old = save_legacy(node.project, attrs)
    old_bytes = old["path"].read_bytes()
    old_manifest = old["manifest"].read_bytes()
    before = await locations.gallery(node.session, node.project)
    assert before["ready"] == 1 and not calls
    assert before["items"][0]["exists"] and not before["items"][0]["current_settings_match"]
    assert Path(before["items"][0]["path"]) == old["path"]
    assert before["items"][0]["prompt"] == json.loads(old["manifest"].read_text(encoding="utf-8"))["prompt"]
    assert before["items"][0]["media_settings"] == old["media"]
    assert before["items"][0]["selected_media_settings"]["aspect_slug"] == "9_16"
    assert before["items"][0]["selected_prompt"] == locations.location_spec(node.project, attrs)["prompt"]
    assert await locations.render_missing(node.session, node.project, retry_run="a" * 32) == (1, 0)
    new = reference.reference_info(node.project, attrs)
    assert Path(new["path"]) != old["path"] and new["media_settings"]["aspect_slug"] == "9_16"
    # Simulate a separate reader before publication metadata is committed:
    # both PNGs are present, but the old background media must not hide the new one.
    unpublished = dict(node.project.meta)
    unpublished.pop("published_location_references")
    node.project.meta = unpublished
    disk_gallery = await locations.gallery(node.session, node.project)
    assert Path(disk_gallery["items"][0]["path"]) == Path(new["path"])
    assert disk_gallery["items"][0]["current_settings_match"]
    assert disk_gallery["items"][0]["prompt"] == json.loads(Path(new["manifest"]).read_text(encoding="utf-8"))["prompt"]
    assert await locations.render_missing(node.session, node.project, retry_run="a" * 32) == (0, 1)
    assert old["path"].read_bytes() == old_bytes and old["manifest"].read_bytes() == old_manifest
    assert len(calls) == 1
    # A change of selected quality creates another immutable variant, not a
    # silent skip or overwrite of the published high-quality reference.
    meta = copy.deepcopy(node.project.meta)
    meta["canvas_graph"]["nodes"][0]["data"]["imageQuality"] = "low"
    node.project.meta = meta
    assert not (await locations.gallery(node.session, node.project))["items"][0]["current_settings_match"]
    new_bytes = Path(new["path"]).read_bytes()
    assert await locations.render_missing(node.session, node.project, retry_run="b" * 32) == (1, 0)
    assert len(calls) == 2 and calls[-1][1]["json"]["quality"] == "low"
    assert Path(new["path"]).read_bytes() == new_bytes
    assert old["path"].read_bytes() == old_bytes


@pytest.mark.asyncio
async def test_failure_does_not_stop_other_locations_or_allow_hidden_retries(node, monkeypatch):
    calls = mock_transport(monkeypatch, reject_codes={"16"})
    await restrict(node, monkeypatch, count=2)
    node.project.meta = {**node.project.meta, "locations_retry_run": "a" * 32}
    await generate_locations.run(node.session, node.project)
    assert len(calls) == 2  # one refused, one successful, never retry/soften.
    assert node.project.status == ProjectStatus.locations_ready
    assert node.project.meta["location_render_failures"]["codes"] == ["f16"]
    assert "f17" in node.project.meta["published_location_references"]
    gallery = await locations.gallery(node.session, node.project)
    cards = {item["code"]: item for item in gallery["items"]}
    assert cards["f16"]["error"] == node.project.meta["location_render_failures"]["errors"]["f16"]
    assert cards["f17"]["exists"] and cards["f17"]["error"] is None
    await locations.render_missing(node.session, node.project, retry_run="a" * 32)
    await locations.render_missing(node.session, node.project)
    assert len(calls) == 4
    await locations.render_missing(node.session, node.project, retry_run="b" * 32)
    assert len(calls) == 5  # no claim gate; ready f17 still reuses without a post.
    assert node.source.read_bytes() == node.source_bytes


@pytest.mark.asyncio
async def test_same_manual_run_does_not_block_changed_media(node, monkeypatch):
    calls = mock_transport(monkeypatch, reject_codes={"16"})
    await restrict(node, monkeypatch)
    await locations.render_missing(node.session, node.project, retry_run="a" * 32)
    meta = copy.deepcopy(node.project.meta)
    meta["canvas_graph"]["nodes"][0]["data"]["imageQuality"] = "low"
    node.project.meta = meta
    await locations.render_missing(node.session, node.project, retry_run="a" * 32)
    assert len(calls) == 2
    assert calls[-1][1]["json"]["quality"] == "low"
    assert node.project.meta["location_render_failures"]["codes"] == ["f16"]


@pytest.mark.asyncio
async def test_wrong_response_dimensions_are_saved_without_damaging_old_png(node, monkeypatch):
    calls = mock_transport(monkeypatch, wrong_size=True)
    attrs = (await restrict(node, monkeypatch))["f16"]
    old = save_legacy(node.project, attrs)
    original = old["path"].read_bytes()
    assert await locations.render_missing(node.session, node.project) == (0, 0)
    assert len(calls) == 1
    assert old["path"].read_bytes() == original
    item = (await locations.gallery(node.session, node.project))["items"][0]
    assert "не принято" in item["error"]
    rejected = list((node.project.data_dir / "backgrounds/topdown").glob("*.rejected"))
    assert len(rejected) == 1
    with Image.open(rejected[0]) as image:
        assert image.size == (1024, 1024)


@pytest.mark.asyncio
async def test_existing_same_contract_is_reused_without_hash_verification(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    attrs = (await restrict(node, monkeypatch))["f16"]
    await locations.render_missing(node.session, node.project)
    info = reference.reference_info(node.project, attrs)
    Path(info["path"]).write_bytes(b"tampered PNG")
    assert await locations.render_missing(node.session, node.project, retry_run="b" * 32) == (0, 1)
    assert len(calls) == 1
    item = (await locations.gallery(node.session, node.project))["items"][0]
    assert item["exists"] and item["error"] is None
    assert Path(info["path"]).read_bytes() == b"tampered PNG"


@pytest.mark.asyncio
async def test_old_horizontal_media_cannot_skip_new_vertical_contract(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    attrs = (await restrict(node, monkeypatch))["f16"]
    old = save_legacy(node.project, attrs)
    originals = {path: path.read_bytes() for path in (old["path"], old["manifest"])}
    meta = copy.deepcopy(node.project.meta)
    meta["canvas_graph"]["nodes"][0]["data"].update(aspectRatio="3:2", imageResolution="1K", imageQuality="low")
    node.project.meta = meta
    assert await locations.render_missing(node.session, node.project) == (1, 0)
    assert len(calls) == 1
    assert all(path.read_bytes() == raw for path, raw in originals.items())
    selected = reference.reference_info(node.project, attrs)
    assert Path(selected["path"]) != old["path"]
    assert (await locations.gallery(node.session, node.project))["items"][0]["current_settings_match"]


@pytest.mark.asyncio
async def test_changed_passport_history_stays_visible_without_paid_calls(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    await restrict(node, monkeypatch)
    await locations.render_missing(node.session, node.project)
    payload = json.loads(node.source.read_text(encoding="utf-8"))
    payload["локации"][0]["паспорт"]["description"] += " Different permanent architecture."
    node.source.write_text(json.dumps(payload), encoding="utf-8")
    assert len(calls) == 1
    item = (await locations.gallery(node.session, node.project))["items"][0]
    assert item["exists"] and item["error"] is None
    assert not item["current_settings_match"]  # new accepted text is a future variant, not a blocking error.


@pytest.mark.asyncio
async def test_renderer_uses_saved_metadata_without_manifest_source_or_prompt_verification(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    attrs = (await restrict(node, monkeypatch))["f16"]
    await locations.render_missing(node.session, node.project)
    info = reference.reference_info(node.project, attrs)
    manifest = Path(info["manifest"])
    saved = json.loads(manifest.read_text(encoding="utf-8"))
    changed = {**saved, "source_key": "another-accepted-source"}
    manifest.write_text(json.dumps(changed), encoding="utf-8")
    assert (await locations.gallery(node.session, node.project))["items"][0]["exists"]
    changed = {**saved, "prompt": "SAVED METADATA WITHOUT HASH GATE"}
    manifest.write_text(json.dumps(changed), encoding="utf-8")
    item = (await locations.gallery(node.session, node.project))["items"][0]
    assert item["exists"] and item["prompt"] == changed["prompt"] and item["error"] is None
    assert await locations.render_missing(node.session, node.project) == (0, 1)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("suffix", "image_format"), [(".jpg", "JPEG"), (".webp", "WEBP")])
async def test_provider_actual_path_and_format_normalize_without_second_request(node, monkeypatch, suffix, image_format):
    from app.services import outsee_retry

    attrs = (await restrict(node, monkeypatch))["f16"]
    cfg = {"model_slug": "seedream-4", "aspect_slug": "16:9", "resolution_slug": "2K", "quality_slug": None}
    monkeypatch.setattr(locations, "media_settings", lambda project: dict(cfg))
    returned = []
    decoded_pixels = []
    async def generate(*args, **kwargs):
        assert kwargs["out_path"].name.endswith(".part.png")
        assert kwargs["model_slug"] == "seedream-4"
        assert kwargs["preserve_prompt"] and kwargs["max_attempts_per_prompt"] == 1
        actual = kwargs["out_path"].with_suffix(suffix)
        Image.new("RGB", (320, 180), "brown").save(actual, format=image_format)
        with Image.open(actual) as image:
            decoded_pixels.extend(image.getdata())
        returned.append(actual)
        return GenerationResult(file_path=actual, gen_id=None, raw_url="")
    draw = AsyncMock(side_effect=generate)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", draw)
    assert await locations.render_missing(node.session, node.project, retry_run="a" * 32) == (1, 0)
    assert draw.await_count == 1
    info = reference.reference_info(node.project, attrs)
    with Image.open(info["path"]) as image:
        assert image.format == "PNG" and image.size == (320, 180)
        assert list(image.getdata()) == decoded_pixels
    assert all(not path.exists() for path in returned)
    assert not list((node.project.data_dir / "backgrounds/topdown").glob("*.part.*"))
    assert await locations.render_missing(node.session, node.project, retry_run="a" * 32) == (0, 1)
    assert draw.await_count == 1


@pytest.mark.asyncio
async def test_provider_returned_actual_path_is_published_without_modifying_original(node, monkeypatch):
    from app.services import outsee_retry

    await restrict(node, monkeypatch)
    foreign = node.project.data_dir / "do-not-touch.png"
    foreign.write_bytes(png((2560, 1440)))
    original = foreign.read_bytes()
    draw = AsyncMock(return_value=GenerationResult(file_path=foreign, gen_id=None, raw_url=""))
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", draw)
    assert await locations.render_missing(node.session, node.project) == (1, 0)
    assert draw.await_count == 1 and foreign.read_bytes() == original
    assert node.project.meta.get("published_location_references")
    item = (await locations.gallery(node.session, node.project))["items"][0]
    assert item["exists"] and Path(item["path"]) != foreign and not item["error"]


@pytest.mark.asyncio
async def test_all_twelve_clay_specs_ignore_selected_style_without_mutating_accepted_data(node, monkeypatch):
    accepted = await locations.load_locations(node.session, node.project)
    def no_style_lookup(project):
        raise AssertionError("A technical geometry proxy must not read the selected project STYLE")
    monkeypatch.setattr(backgrounds_render, "project_style", no_style_lookup)
    cfg = locations.media_settings(node.project)
    specs = [locations.location_spec(node.project, attrs, media=cfg) for attrs in accepted.values()]
    assert len(specs) == 12
    for spec in specs:
        assert spec["version"] == 2 and spec["reference_contract"] == reference.UNTEXTURED_REFERENCE_CONTRACT
        assert spec["style"] == spec["style_block"] == ""
        assert spec["passport"]["description"] in spec["prompt"]
        assert spec["canonical_en_card"] in spec["prompt"]
        assert spec["reference_contract"] == "location_opposite_views_v1"
        assert spec["layout"] == "two_views_9x16"
        assert spec["view_orientations"] == {"upper": "north", "lower": "south"}
        assert "real colours, materials, textures" in spec["prompt"]
        assert "STRICT UNTEXTURED" not in spec["prompt"]
    assert node.source.read_bytes() == node.source_bytes
    assert {entity.code: entity.attrs for entity in
            (await node.session.execute(select(Entity))).scalars().all()} == node.accepted


@pytest.mark.asyncio
async def test_four_old_material_pngs_stay_visible_but_cannot_skip_new_clay_contract(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    accepted = await locations.load_locations(node.session, node.project)
    cfg = locations.media_settings(node.project)
    selected = {}
    actual_prompts = {}
    originals = {}
    for code, attrs in list(accepted.items())[:4]:
        selected[code], actual_prompts[code] = save_old_appearance_contract(node.project, attrs, cfg)
        for field in ("path", "manifest"):
            path = Path(selected[code][field])
            originals[path] = path.read_bytes()
    node.project.meta = {**node.project.meta, "published_location_references": selected}
    gallery = await locations.gallery(node.session, node.project)
    assert gallery["total"] == 12 and gallery["ready"] == 4 and not calls
    for item in gallery["items"][:4]:
        assert item["exists"] and item["preview_url"] and item["stale"] and item["stale_reason"]
        assert not item["current_settings_match"] and item["error"] is None
        assert item["prompt"] == actual_prompts[item["code"]]
        assert item["prompt"] != item["selected_prompt"]
        assert "TWO OPPOSITE VIEWPOINTS" in item["selected_prompt"]
        assert "STRICT UNTEXTURED" not in item["selected_prompt"]
        info = reference.reference_info(node.project, accepted[item["code"]])
        assert not info["ready"] and info["stale"]
    assert not await ready_status_confirmed_by_data(node.session, node.project, ProjectStatus.locations_ready)
    assert await locations.render_missing(node.session, node.project, retry_run="a" * 32) == (12, 0)
    assert len(calls) == 12
    assert all(path.read_bytes() == payload for path, payload in originals.items())
    gallery = await locations.gallery(node.session, node.project)
    assert all(item["exists"] and not item["stale"] and item["current_settings_match"] for item in gallery["items"])
    assert await ready_status_confirmed_by_data(node.session, node.project, ProjectStatus.locations_ready)
    assert node.source.read_bytes() == node.source_bytes
    assert await locations.render_missing(node.session, node.project) == (0, 12)
    assert len(calls) == 12


@pytest.mark.asyncio
async def test_stale_png_integrity_is_still_fail_closed_for_gallery_and_backgrounds(node, monkeypatch):
    calls = mock_transport(monkeypatch)
    attrs = (await restrict(node, monkeypatch))["f16"]
    selected, _ = save_old_appearance_contract(node.project, attrs, locations.media_settings(node.project))
    node.project.meta = {**node.project.meta, "published_location_references": {"f16": selected}}
    Path(selected["path"]).write_bytes(b"tampered old PNG")
    item = (await locations.gallery(node.session, node.project))["items"][0]
    assert item["exists"] and item["stale"] and item["error"] is None
    assert not calls


@pytest.mark.asyncio
async def test_progress_and_errors_are_committed_before_next_location_finishes(node, monkeypatch):
    from app.services import outsee_retry

    await restrict(node, monkeypatch, count=4)
    calls = []
    observed = []
    async def generate(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("PRIMARY HTTP 400: exact provider validation reason")
        if len(calls) == 3:
            # A different API request sees committed f16 failure and f17
            # artifact/publication while f18 has not returned an image yet.
            async with node.factory() as observer:
                fresh = await observer.get(Project, node.project.id)
                result = await locations.gallery(observer, fresh)
                cards = {item["code"]: item for item in result["items"]}
                assert result["counts"] == {"queued": 1, "running": 1, "ready": 1, "error": 1}
                assert result["selected_ready"] == 1
                assert cards["f16"]["state"] == "error" and "PRIMARY HTTP 400" in cards["f16"]["error"]
                assert cards["f17"]["state"] == "ready" and cards["f17"]["current_settings_match"]
                assert cards["f18"]["state"] == "running" and cards["f19"]["state"] == "queued"
                assert cards["f16"]["progress"]["started_at"] and cards["f16"]["progress"]["completed_at"]
                assert cards["f18"]["progress"]["started_at"] and not cards["f18"]["progress"]["completed_at"]
                assert len((await observer.execute(select(Artifact))).scalars().all()) == 1
                observed.append(result)
                changed = copy.deepcopy(fresh.meta)
                changed["ui_note"] = "edited during provider wait"
                changed["locations_retry_run"] = "c" * 32  # a newer manual click is not consumed by the old run.
                changed["canvas_graph"]["nodes"][0]["data"]["imageQuality"] = "low"
                fresh.meta = changed
                await observer.commit()
        kwargs["out_path"].write_bytes(png((2560, 1440)))
        return GenerationResult(file_path=kwargs["out_path"], gen_id=None, raw_url="")
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", AsyncMock(side_effect=generate))
    node.project.meta = {**node.project.meta, "locations_retry_run": "a" * 32}
    await generate_locations.run(node.session, node.project)
    assert len(observed) == 1
    assert len(calls) == 4 and all(call["quality"] == "high" for call in calls)  # run snapshot unchanged.
    async with node.factory() as observer:
        fresh = await observer.get(Project, node.project.id)
        assert fresh.meta["ui_note"] == "edited during provider wait"
        assert fresh.meta["locations_retry_run"] == "c" * 32
        assert fresh.meta["canvas_graph"]["nodes"][0]["data"]["imageQuality"] == "low"
        assert set(fresh.meta["published_location_references"]) == {"f17", "f18", "f19"}
        assert fresh.meta["location_render_progress"]["state"] == "error"
        assert fresh.meta["location_render_progress"]["completed_at"]
    assert node.source.read_bytes() == node.source_bytes


@pytest.mark.asyncio
async def test_explicit_reentry_has_no_claim_gate_and_reports_provider_diagnostic(node, monkeypatch):
    from app.services import outsee_retry

    await restrict(node, monkeypatch)
    draw = AsyncMock(side_effect=RuntimeError("PRIMARY PROVIDER RESPONSE: unsupported parameter"))
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", draw)
    await locations.render_missing(node.session, node.project, retry_run="a" * 32)
    for retry_run in ("a" * 32, None):
        await locations.render_missing(node.session, node.project, retry_run=retry_run)
        error = node.project.meta["location_render_failures"]["errors"]["f16"]
        assert error == "PRIMARY PROVIDER RESPONSE: unsupported parameter"
        row = node.project.meta["location_render_progress"]["items"]["f16"]
        assert row["error"] == error and "blocked_reason" not in row
    assert draw.await_count == 3


@pytest.mark.asyncio
async def test_relaxed_result_keeps_actual_dimensions_and_ignores_old_claims_and_temps(node, monkeypatch):
    from app.services import outsee_retry

    attrs = (await restrict(node, monkeypatch))["f16"]
    spec = locations.location_spec(node.project, attrs)
    spec["path"].parent.mkdir(parents=True, exist_ok=True)
    old_claim = spec["path"].with_suffix(".attempt.json")
    old_claim.write_text('{"status":"old_failed"}', encoding="utf-8")
    old_temp = spec["path"].with_name(spec["path"].stem + ".part.png")
    old_temp.write_bytes(b"old partial file")
    calls = []
    async def generate(*args, **kwargs):
        calls.append(kwargs)
        assert kwargs.get("validate_response", True) is True
        assert kwargs["model_slug"] == spec["media"]["model_slug"]
        assert kwargs["prompt"] == spec["prompt"]
        external = node.project.data_dir / "provider-returned-file.bmp"
        Image.new("RGB", (997, 613), "brown").save(external, format="BMP")
        return GenerationResult(file_path=external, gen_id=None, raw_url="")
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", AsyncMock(side_effect=generate))
    assert await locations.render_missing(node.session, node.project) == (1, 0)
    assert len(calls) == 1
    item = (await locations.gallery(node.session, node.project))["items"][0]
    assert item["exists"] and item["dimensions"] == [997, 613] and item["error"] is None
    with Image.open(item["path"]) as image:
        assert image.size == (997, 613) and image.format == "PNG"
    assert old_claim.read_text(encoding="utf-8") == '{"status":"old_failed"}'
    assert old_temp.read_bytes() == b"old partial file"


@pytest.mark.asyncio
async def test_relaxed_rejected_recovery_uses_no_post_and_preserves_occupied_paths(node, monkeypatch):
    from app.services import outsee_retry

    attrs = (await restrict(node, monkeypatch))["f16"]
    spec = locations.location_spec(node.project, attrs)
    spec["path"].parent.mkdir(parents=True, exist_ok=True)
    spec["path"].write_bytes(b"previous file must not be overwritten")
    spec["manifest"].write_text("previous manifest", encoding="utf-8")
    rejected = spec["path"].with_name(spec["path"].stem + ".part.png.rejected")
    rejected.write_bytes(png((1536, 1024)))
    before = {path: path.read_bytes() for path in (spec["path"], spec["manifest"], rejected)}
    draw = AsyncMock(side_effect=AssertionError("already paid result must not be posted again"))
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", draw)
    assert await locations.render_missing(node.session, node.project) == (1, 0)
    assert draw.await_count == 0
    item = (await locations.gallery(node.session, node.project))["items"][0]
    assert item["exists"] and item["dimensions"] == [1536, 1024]
    assert Path(item["path"]) != spec["path"]
    assert all(path.read_bytes() == raw for path, raw in before.items())
    assert await locations.render_missing(node.session, node.project) == (0, 1)
    assert draw.await_count == 0


@pytest.mark.asyncio
async def test_missing_project_is_404_and_gallery_has_no_paid_post_route(node):
    with pytest.raises(HTTPException) as caught:
        await location_images.list_location_images(node.project.id + 100, session=node.session)
    assert caught.value.status_code == 404
    assert all(route.methods == {"GET"} for route in location_images.router.routes)
