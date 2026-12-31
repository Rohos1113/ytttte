"""Offline v2 reference/render contract: mocked DB and tiny Pillow images only."""
import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.services.plan_cinema import backgrounds_render as backgrounds
from app.services.plan_cinema import image_prompt_refs_v2 as refs_v2
from app.services.plan_cinema import shots_render as render
from app.services.plan_cinema.background_sheets import POSITIONS, location_sheets
from app.services.plan_cinema.image_prompts_v2 import source_fingerprint

CFG = {"model_slug": "offline-model", "aspect_slug": "3:2", "resolution_slug": "2K", "quality_slug": None}
COLORS = [(240, 10, 10), (10, 240, 10), (10, 10, 240), (240, 240, 10)]


def png(path, color=(50, 100, 150), size=(12, 8)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


class Session:
    def __init__(self):
        self.artifacts = []
        self.commit = AsyncMock()
        self.flush = AsyncMock()
        self.execute = AsyncMock(side_effect=self.rows)

    def rows(self, query):
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: self.artifacts, first=lambda: None))

    def add(self, artifact):
        self.artifacts.append(artifact)


@pytest.fixture
def world(monkeypatch, tmp_path):
    from app.services import media_route, outsee_retry

    monkeypatch.setattr(backgrounds, "project_style", lambda project: ("", "", ""))
    monkeypatch.setattr(backgrounds, "_background_media_settings", lambda project: dict(CFG))
    monkeypatch.setattr(render, "_model_settings", lambda project: dict(CFG))
    monkeypatch.setattr(media_route, "image_provider_for", lambda slug: "pay52")
    forbidden = AsyncMock(side_effect=AssertionError("no provider/LLM calls in reference tests"))
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", forbidden)
    project = SimpleNamespace(id=4, data_dir=tmp_path, meta={})
    registry = {code: {"id": code, "внешность": f"look {code}"} for code in ("c03", "c12", "c02", "c04")}
    bg = {"id": "f01", "background_plan_version": 2, "location_id": "room", "source_key": "accepted",
          "промт": "An empty room.",
          "виды": [{"id": f"v{i:02d}", "промт": f"Explicit empty view {i}."} for i in range(1, 11)]}
    bgs = {"f01": bg}
    artifacts = []
    for sheet in location_sheets("f01", bg):
        code, attrs = sheet["code"], sheet["attrs"]
        path = tmp_path / "backgrounds" / f"{code}.png"
        png(path, size=(24, 16))
        image = Image.new("RGB", (24, 16))
        for i, color in enumerate(COLORS):
            image.paste(color, ((i % 2) * 12, (i // 2) * 8, (i % 2 + 1) * 12, (i // 2 + 1) * 8))
        image.save(path)
        info = backgrounds.build_background_prompt(project, attrs)
        meta = {"background": code, "prompt": info["prompt"], "source_key": "accepted", "location_code": "f01",
                "sheet_number": attrs["sheet_number"], "sheet_panels": copy.deepcopy(attrs["sheet_panels"]),
                "mtime": int(path.stat().st_mtime),
                "fingerprint": backgrounds.prompt_fingerprint(info["prompt"], "", info.get("layout_reference"), CFG)}
        artifacts.append(SimpleNamespace(path=str(path), meta=meta))
    for code in registry:
        png(tmp_path / "characters" / f"{code}.png")
    for code in ("i01", "i02"):
        png(tmp_path / "items" / f"{code}.png")

    def state(view, visible):
        i = int(view[1:]) - 1
        return {"prompt": f"Exact static {view} prompt without style.",
                "visible_characters": [{"code": code, "position": "screen-left", "visibility": "hands"} for code in visible],
                "background": {"background_code": "f01", "location_id": "room", "source_key": "accepted",
                               "view_id": view, "sheet_code": "f01" if i < 4 else f"f01-s{i // 4 + 1:02d}",
                               "panel": i % 4 + 1, "position": POSITIONS[i % 4]}}

    card = {"id": "S17-K15", "кто": "c03", "действие": "raw accepted action", "предметы": [],
            "промт_картинки": "OLD LEGACY PROMPT", "пространство": {"state": {"c03": {"appearance": "c12"}}},
            "image_prompt": {"version": 2, "status": "ready", "reasons": [], "source_fingerprint": "",
                                "start": state("v09", ["c12", "c02", "c04"]), "end": state("v10", [])}}
    scene = SimpleNamespace(number=17, uuid="scene-17", attrs={"источник": "pk", "кадры": [card]})
    def refresh():
        card["image_prompt"].update(source_fingerprint=source_fingerprint(card, scene.attrs, registry, bgs))
    refresh()
    sources = AsyncMock(return_value=([scene], registry, bgs))
    monkeypatch.setattr(refs_v2, "_current_sources", sources)
    monkeypatch.setattr(refs_v2, "_background_artifacts", AsyncMock(return_value=artifacts))
    return SimpleNamespace(project=project, card=card, scene=scene, characters=registry, backgrounds=bgs,
                           artifacts=artifacts, session=Session(), provider=forbidden, refresh=refresh, sources=sources)


@pytest.mark.asyncio
async def test_manual_edit_in_image_prompt_is_used_by_resolver(world):
    edited = world.card["image_prompt"]["start"]["prompt"] + "\nMANUAL EDIT"
    world.card["image_prompt"]["start"]["prompt"] = edited
    result = await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    assert result.prompt == edited


@pytest.mark.asyncio
async def test_all_actual_appearances_crop_third_sheet_and_all_explicit_items(world):
    world.card["предметы"] = ["i01", "i02"]
    world.refresh()
    before = copy.deepcopy(world.card)
    result = await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    assert [p.name for p in result.refs[:3]] == ["c12.png", "c02.png", "c04.png"]
    assert len(result.refs) == 6
    assert result.refs[-2:] == [Path(world.project.data_dir) / "items" / f"{code}.png" for code in ("i01", "i02")]
    crop = result.refs[3]
    assert crop.is_relative_to(Path(world.project.data_dir) / ".cache" / "image_prompt_v2")
    with Image.open(crop) as image:
        assert image.size == (12, 8) and image.getpixel((4, 4)) == COLORS[0]
    assert "c03.png" not in [p.name for p in result.refs]
    assert result.prompt == world.card["image_prompt"]["start"]["prompt"]
    assert result.fingerprint.startswith("v2:") and world.card == before
    world.provider.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(2560, 1441), (25, 17), (25, 16)])
@pytest.mark.parametrize("panel", [1, 2, 3, 4])
async def test_odd_sheet_dimensions_preserve_exact_quadrant_and_remainder(world, size, panel):
    width, height = size
    mid_x, mid_y = width // 2, height // 2
    artifact = world.artifacts[0]
    path = Path(artifact.path)
    image = Image.new("RGB", size)
    boxes = [(0, 0, mid_x, mid_y), (mid_x, 0, width, mid_y),
             (0, mid_y, mid_x, height), (mid_x, mid_y, width, height)]
    for color, box in zip(COLORS, boxes, strict=True):
        image.paste(color, box)
    image.save(path)
    artifact.meta["mtime"] = int(path.stat().st_mtime)
    binding = copy.deepcopy(world.card["image_prompt"]["start"]["background"])
    binding.update(view_id=f"v{panel:02d}", sheet_code="f01", panel=panel, position=POSITIONS[panel - 1])
    crop = refs_v2._sheet_reference(world.project, binding, world.backgrounds, world.artifacts)
    left, top, right, bottom = boxes[panel - 1]
    with Image.open(crop) as result:
        assert result.size == (right - left, bottom - top)
        assert result.getpixel((0, 0)) == COLORS[panel - 1]
        assert result.getpixel((result.width - 1, result.height - 1)) == COLORS[panel - 1]
    world.provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_actual_pnn_item_reference_is_kept_and_missing_pnn_does_not_fallback(world):
    exact = png(Path(world.project.data_dir) / "items" / "p01.png")
    world.card["предметы"] = ["p01"]
    world.refresh()
    resolved = await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    assert resolved.refs[-1] == exact
    world.card["предметы"] = ["p02"]
    world.refresh()
    png(Path(world.project.data_dir) / "items" / "predmet2_legacy.png")
    with pytest.raises(refs_v2.ImagePromptV2Error, match="missing items reference: p02"):
        await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    world.provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_character_does_not_accept_rejected_or_other_code_image(world):
    world.card["image_prompt"]["start"]["visible_characters"] = [
        {"code": "c06", "position": "screen-left", "visibility": "full"},
    ]
    world.characters["c06"] = {"id": "c06", "внешность": "accepted look"}
    world.refresh()
    png(Path(world.project.data_dir) / "characters" / "c06.png.rejected")
    with pytest.raises(refs_v2.ImagePromptV2Error, match="missing characters reference: c06"):
        await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    world.provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_cast_does_not_pull_people_from_who_and_end_has_own_panel(world):
    start = await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    end = await refs_v2.resolve_card_refs(world.session, world.project, world.card, phase="end")
    assert len(end.refs) == 1 and end.prompt != start.prompt
    with Image.open(end.refs[0]) as image:
        assert image.getpixel((4, 4)) == COLORS[1]
    assert start.refs[3] != end.refs[0]


@pytest.mark.asyncio
async def test_start_does_not_require_unrendered_end_artifact(world):
    world.card["image_prompt"]["end"]["background"].update(view_id="v05", sheet_code="f01-s02", panel=1, position="top-left")
    world.artifacts[:] = [a for a in world.artifacts if a.meta["background"] != "f01-s02"]
    await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    with pytest.raises(refs_v2.ImagePromptV2Error, match="artifact"):
        await refs_v2.resolve_card_refs(world.session, world.project, world.card, phase="end")


@pytest.mark.asyncio
@pytest.mark.parametrize("change, expected", [
    ("binding_source", "source_key/location_id"), ("binding_location", "source_key/location_id"),
    ("wrong_sheet", "sheet/panel/position"), ("padding", "sheet/panel/position"),
    ("position", "sheet/panel/position"), ("missing_view", "accepted background view"),
    ("artifact_source", "source/sheet_panels"), ("artifact_mapping", "source/sheet_panels"),
    ("artifact_padding", "source/sheet_panels"), ("hash", "prompt hash"), ("prompt", "prompt hash"),
    ("missing_artifact", "artifact"), ("duplicate_artifact", "artifact"),
    ("missing_file", "sheet file"), ("wrong_file", "sheet file"), ("mtime", "mtime"),
    ("invalid_image", "sheet image"), ("missing_character", "characters reference"),
    ("missing_visible", "visible_characters"), ("missing_item", "items reference"),
])
async def test_missing_and_stale_inputs_fail_closed(world, change, expected):
    binding = world.card["image_prompt"]["start"]["background"]
    artifact = world.artifacts[-1]
    if change == "source":
        world.card["действие"] = "changed current action"
    elif change == "missing_entity":
        world.backgrounds.clear()
    elif change == "binding_source":
        binding["source_key"] = "old"
    elif change == "binding_location":
        binding["location_id"] = "another"
    elif change == "wrong_sheet":
        binding["sheet_code"] = "f01"
    elif change == "padding":
        binding.update(view_id="v10", panel=3, position="bottom-left")
    elif change == "position":
        binding["position"] = "top-right"
    elif change == "missing_view":
        binding["view_id"] = "v99"
    elif change == "artifact_source":
        artifact.meta["source_key"] = "old"
    elif change == "artifact_mapping":
        artifact.meta["sheet_panels"][0]["view_id"] = "v01"
    elif change == "artifact_padding":
        artifact.meta["sheet_panels"][0]["repeated_padding"] = True
    elif change == "hash":
        artifact.meta["fingerprint"] = "old hash"
    elif change == "prompt":
        artifact.meta["prompt"] = "old prompt"
    elif change == "missing_artifact":
        world.artifacts.pop()
    elif change == "duplicate_artifact":
        world.artifacts.append(copy.deepcopy(artifact))
    elif change == "missing_file":
        path = Path(artifact.path)
        assert path.parent == Path(world.project.data_dir) / "backgrounds"
        path.unlink()
    elif change == "wrong_file":
        artifact.path = str(Path(world.project.data_dir) / "backgrounds" / "f01.png")
    elif change == "mtime":
        artifact.meta["mtime"] -= 10
    elif change == "invalid_image":
        Path(artifact.path).write_bytes(b"not an image" * 20)
        artifact.meta["mtime"] = int(Path(artifact.path).stat().st_mtime)
    elif change == "missing_character":
        path = Path(world.project.data_dir) / "characters" / "c12.png"
        assert path.parent == Path(world.project.data_dir) / "characters"
        path.unlink()
    elif change == "missing_visible":
        world.card["image_prompt"]["start"].pop("visible_characters")
    elif change == "missing_item":
        world.card["предметы"] = ["i99"]
        world.refresh()
    with pytest.raises(refs_v2.ImagePromptV2Error, match=expected):
        await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    world.provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_changed_source_reuses_published_prompt(world):
    world.card["действие"] = "changed current action"
    result = await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    assert result.prompt == world.card["image_prompt"]["start"]["prompt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["blocked", "skipped_unsupported_layout", "invalid"])
async def test_status_guard_records_reason_even_with_old_prompt_and_existing_png(world, status):
    payload = world.card["image_prompt"]
    payload.update(status=status, reasons=["accepted camera is unavailable"])
    png(render.shot_path(world.project, world.card["id"]))
    assert await render.render_missing(world.session, world.project, [world.scene]) == (0, 0)
    assert status in world.project.meta["shot_render_failures"]["errors"][world.card["id"]]
    assert "accepted camera" in world.project.meta["shot_render_failures"]["errors"][world.card["id"]]
    world.provider.assert_not_awaited()
    world.sources.assert_not_awaited()


@pytest.mark.asyncio
async def test_v2_without_legacy_prompt_still_enters_guard(world):
    world.card.pop("промт_картинки")
    world.card["image_prompt"]["status"] = "blocked"
    assert render.iter_shot_cards([world.scene]) == [(17, world.card)]
    assert await render.render_missing(world.session, world.project, [world.scene]) == (0, 0)
    assert world.project.meta["shot_render_failures"]["codes"] == ["S17-K15"]


@pytest.mark.asyncio
async def test_render_transport_preserves_full_prompt_and_all_refs_cache_tracks_file_contents(world, monkeypatch):
    from app.services import outsee_retry

    prompt = "Full accepted camera details without style. " * 180
    world.card["image_prompt"]["start"]["prompt"] = prompt
    sent = []
    async def generate(*args, **kwargs):
        sent.append(kwargs)
        png(kwargs["out_path"])
    provider = AsyncMock(side_effect=generate)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", provider)
    assert await render.render_missing(world.session, world.project, [world.scene]) == (1, 0)
    assert sent[0]["prompt"] == prompt
    assert sent[0]["preserve_prompt"] and not sent[0]["gpt_rewrite"]
    assert sent[0]["max_attempts_per_prompt"] == 1
    assert [p.name for p in sent[0]["reference_image"][:3]] == ["c12.png", "c02.png", "c04.png"]
    assert len(sent[0]["reference_image"]) == 4
    assert await render.render_missing(world.session, world.project, [world.scene]) == (0, 1)
    png(Path(world.project.data_dir) / "characters" / "c12.png", (9, 8, 7))
    assert await render.render_missing(world.session, world.project, [world.scene]) == (1, 0)
    assert provider.await_count == 2
    assert world.session.artifacts[0].meta["image_prompt_version"] == 2
    assert world.session.artifacts[0].meta["fingerprint"].startswith("v2:")


@pytest.mark.asyncio
async def test_render_end_missing_draws_end_prompt_to_own_shot(world, monkeypatch):
    from app.services import outsee_retry

    end_prompt = "Full accepted END camera details. " * 100
    world.card["image_prompt"]["end"]["prompt"] = end_prompt
    sent = []

    async def generate(*args, **kwargs):
        sent.append(kwargs)
        png(kwargs["out_path"])

    provider = AsyncMock(side_effect=generate)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", provider)
    assert await render.render_end_missing(world.session, world.project, [world.scene]) == (1, 0)
    assert sent[0]["prompt"] == end_prompt
    end_id = render.end_shot_id(world.card["id"])
    assert render.shot_path(world.project, end_id).is_file()
    assert render.shot_path(world.project, world.card["id"]).is_file() is False
    assert world.session.artifacts[-1].meta["shot_id"] == end_id
    assert world.session.artifacts[-1].meta["frame_number"] == 17
    assert await render.render_end_missing(world.session, world.project, [world.scene]) == (0, 1)
    assert provider.await_count == 1


@pytest.mark.asyncio
async def test_v2_never_reuses_unproven_legacy_png(world, monkeypatch):
    from app.services import outsee_retry

    png(render.shot_path(world.project, world.card["id"]))
    async def generate(*args, **kwargs):
        png(kwargs["out_path"])
    provider = AsyncMock(side_effect=generate)
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", provider)
    assert await render.render_missing(world.session, world.project, [world.scene]) == (1, 0)
    provider.assert_awaited_once()


@pytest.mark.parametrize("backend,count,allowed", [("outsee", 9, True), ("outsee", 10, False),
                                                   ("minimax", 2, False), ("pay52", 16, True), ("unknown", 1, False)])
def test_reference_transport_limits_are_explicit(monkeypatch, backend, count, allowed):
    from app.services import media_route

    monkeypatch.setattr(media_route, "image_provider_for", lambda slug: backend)
    refs = [Path(f"ref-{i}.png") for i in range(count)]
    if allowed:
        refs_v2.validate_reference_transport(SimpleNamespace(), refs, model_slug="test")
    else:
        with pytest.raises(refs_v2.ImagePromptV2Error, match="transport"):
            refs_v2.validate_reference_transport(SimpleNamespace(), refs, model_slug="test")
    assert len(refs) == count


@pytest.mark.parametrize("field", [{"name": "image_url"}, {"name": "image_urls", "max_items": 2}, {"name": "text"}])
def test_kie_scalar_or_catalogue_limits_cannot_silently_drop_refs(monkeypatch, field):
    from app.services import kie_catalog, media_route

    monkeypatch.setattr(media_route, "image_provider_for", lambda slug: "kie")
    monkeypatch.setattr(kie_catalog, "get_model", lambda key: {"fields": [field]})
    with pytest.raises(refs_v2.ImagePromptV2Error, match="reference transport limit"):
        refs_v2.validate_reference_transport(SimpleNamespace(), [Path("a"), Path("b"), Path("c")], model_slug="test")


@pytest.mark.asyncio
async def test_over_limit_render_fails_before_paid_call(world, monkeypatch):
    from app.services import media_route

    monkeypatch.setattr(media_route, "image_provider_for", lambda slug: "minimax")
    assert await render.render_missing(world.session, world.project, [world.scene]) == (0, 0)
    assert "no references dropped" in world.project.meta["shot_render_failures"]["errors"][world.card["id"]]
    world.provider.assert_not_awaited()


def test_sync_legacy_reference_helper_cannot_bypass_v2_guard(world):
    with pytest.raises(refs_v2.ImagePromptV2Error, match="legacy refs forbidden"):
        render._ref_files(world.project, world.card)


@pytest.mark.asyncio
async def test_legacy_references_and_existing_file_skip_are_unchanged(world):
    legacy = {"id": "S1-K1", "кто": "c03 c12", "фон_код": "f01", "предметы": ["i01", "i02"],
              "промт_картинки": "legacy styled prompt"}
    expected = [Path(world.project.data_dir) / "characters" / "c03.png", Path(world.project.data_dir) / "backgrounds" / "f01.png"]
    assert render._ref_files(world.project, legacy) == expected
    frame = SimpleNamespace(number=1, attrs={"кадры": [legacy]})
    png(render.shot_path(world.project, legacy["id"]))
    assert await render.render_missing(world.session, world.project, [frame]) == (0, 1)
    assert world.session.artifacts[0].meta["prompt_chars"] == len(legacy["промт_картинки"])
    world.sources.assert_not_awaited()
    world.provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_montage_choices_are_durable_derived_inputs_without_metadata_writes(world):
    from app.services.plan_cinema.prompt_blocks import prompt_suffix

    state = world.card["image_prompt"]["start"]
    state["reference_descriptions"] = [
        "Image 1 c12", "Image 2 c02", "Image 3 c04", "Image 4 location",
    ]
    state["prompt"] = "BODY\n" + prompt_suffix(state, world.card)
    manual = png(Path(world.project.data_dir) / "refs" / "new.png")
    world.scene.attrs.update({"ref_hidden": "c02", "ref_manual": [
        {"id": "m1", "file": "refs/new.png", "имя": "новый предмет"},
    ]})
    world.refresh()
    before = copy.deepcopy(world.card)
    world.session.execute = AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: [world.scene]),
    ))
    first = await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    second = await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    assert first.refs == second.refs
    assert first.refs[-1] == manual
    assert "c02.png" not in [path.name for path in first.refs]
    assert "Image 2 c04" in first.prompt
    assert "Image 3 location" in first.prompt
    assert "Image 4 — reference: новый предмет" in first.prompt
    assert "Image 2 c02" not in first.prompt
    assert first.prompt == second.prompt
    assert first.fingerprint == second.fingerprint
    assert world.card == before
    png(manual, color=(1, 2, 3))
    changed = await refs_v2.resolve_card_refs(world.session, world.project, world.card)
    assert changed.fingerprint != first.fingerprint
    assert world.card == before
