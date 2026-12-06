"""Locations 2x2 sheet: one file, four audited panels, honest prompt cap, Фоны reference.

The sheet is produced from the selected card prompt; the panel audit and the crop are
derived from the accepted views, never guessed from prose or image content.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.services.plan_cinema import background_reference as reference
from app.services.plan_cinema import backgrounds_render
from app.services.plan_cinema import image_prompt_refs_v2 as refs
from app.services.plan_cinema import location_card_actions as actions
from app.services.plan_cinema import locations_render as locations
from app.services.plan_cinema.image_prompt_refs_v2 import ImagePromptV2Error

MEDIA = {"model_slug": "test-model", "aspect_slug": "16:9", "resolution_slug": "1K", "quality_slug": "low"}
LOCATION_ID = "lower_deck_shooting_range"
GRID_PROMPT = (
    "Generate ONE image with exactly FOUR equal panels in a 2x2 grid. All four panels show the same room "
    "from different cameras, with identical architecture and fixed positions.\n\n"
    "PANEL 1 top-left: elevated overview.\n\n"
    "PANEL 2 top-right: entrance view.\n\n"
    "PANEL 3 bottom-left: reverse view.\n\n"
    "PANEL 4 bottom-right: aisle view.\n"
)
PANEL_COLORS = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0))
PANEL_BOXES = ((0, 0), (400, 0), (0, 200), (400, 200))


def make_project(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(id=1, data_dir=tmp_path, meta={})


def _source_row(code: str, views: int) -> dict:
    return {
        "фон": code,
        "location_id": f"{LOCATION_ID}_{code}",
        "source_key": hashlib.sha256(code.encode()).hexdigest(),
        "паспорт": {"id": f"{LOCATION_ID}_{code}", "name": f"Room {code}",
                    "description": "Fixed empty room; table and four chairs."},
        "result": {"локация": {"промт": f"CANONICAL ROOM {code}"},
                   "виды": [{"id": f"v{index:02d}", "промт": f"ACCEPTED CAMERA {code}-{index}"}
                            for index in range(1, views + 1)]},
    }


def build_cards(tmp_path: Path, *, views: int = 4, codes: tuple[str, ...] = ("f27",)) -> dict[str, dict]:
    """Accepted v2 cards plus the source JSON reference_spec reads accepted passports from."""
    rows = [_source_row(code, views) for code in codes]
    source = tmp_path / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(json.dumps({"локации": rows}, ensure_ascii=False), encoding="utf-8")
    cards = {}
    for row in rows:
        code = row["фон"]
        cards[code] = {"id": code, "background_plan_version": 2, "location_id": row["location_id"],
                       "location_code": code, "source_key": row["source_key"],
                       "место": f"Room {code}", "промт": row["result"]["локация"]["промт"],
                       "виды": row["result"]["виды"]}
    return cards


def sheet_image(size: tuple[int, int] = (800, 400)) -> Image.Image:
    image = Image.new("RGB", size, "white")
    width, height = size[0] // 2, size[1] // 2
    for color, (left, top) in zip(PANEL_COLORS, PANEL_BOXES, strict=True):
        image.paste(Image.new("RGB", (width, height), color), (left, top))
    return image


def write_sheet(spec: dict) -> Path:
    path = Path(spec["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet_image().save(path)
    record = {key: value for key, value in spec.items() if key not in {"path", "manifest"}}
    record.update(image_path=str(path), dimensions=[800, 400],
                  image_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), purpose=locations.TOPDOWN_PURPOSE)
    Path(spec["manifest"]).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return path


def write_legacy(project, attrs) -> dict:
    spec = reference.reference_spec(project, attrs, media_settings=MEDIA)
    path = Path(spec["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet_image().save(path)
    record = {key: value for key, value in spec.items() if key not in {"path", "manifest"}}
    record.update(image_path=str(path), dimensions=[800, 400],
                  image_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    Path(spec["manifest"]).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return spec


def sheet_reference(code: str, path: Path) -> dict:
    return {
        "location_code": code, "layout": "2x2", "sheet_code": code, "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sheet_panels": [
            {"panel": number, "position": locations.POSITIONS[number - 1],
             "view_id": f"v{number:02d}", "repeated_padding": False}
            for number in range(1, 5)
        ],
    }


def test_sheet_card_prompt_gets_one_file_and_audited_panels(tmp_path):
    project = make_project(tmp_path)
    cards = build_cards(tmp_path)
    attrs = {**cards["f27"], "_location_override": {"prompt": GRID_PROMPT}}
    spec = locations.location_spec(project, attrs, media=MEDIA)
    assert spec["layout"] == "2x2"
    assert spec["render_contract"] == locations.SHEET_REFERENCE_CONTRACT
    assert spec["reference_contract"] == locations.SHEET_REFERENCE_CONTRACT
    assert spec["prompt"].startswith("Arrange exactly four equal camera panels")
    assert "OUTPUT FORMAT" not in spec["prompt"] and "2560" not in spec["prompt"]
    assert "2x2" in spec["prompt"] and "PANEL 4 bottom-right" in spec["prompt"]
    assert spec["source_view_ids"] == ["v01", "v02", "v03", "v04"]
    assert [row["panel"] for row in spec["sheet_panels"]] == [1, 2, 3, 4]
    assert [row["position"] for row in spec["sheet_panels"]] == list(locations.POSITIONS)
    assert [row["view_id"] for row in spec["sheet_panels"]] == ["v01", "v02", "v03", "v04"]
    assert not any(row["repeated_padding"] for row in spec["sheet_panels"])
    assert spec["prompt_trim"]["trimmed"] is False
    assert spec["prompt_trim"]["prompt_chars"] == len(spec["prompt"])
    assert spec["prompt_trim"]["prompt_chars_before"] == len(spec["prompt"])


def test_short_view_set_is_padded_and_flagged(tmp_path):
    project = make_project(tmp_path)
    attrs = {**build_cards(tmp_path, views=2)["f27"], "_location_override": {"prompt": GRID_PROMPT}}
    spec = locations.location_spec(project, attrs, media=MEDIA)
    assert [row["view_id"] for row in spec["sheet_panels"]] == ["v01", "v02", "v02", "v02"]
    assert [row["repeated_padding"] for row in spec["sheet_panels"]] == [False, False, True, True]
    assert spec["source_view_ids"] == ["v01", "v02"]


def test_local_card_without_views_keeps_single_image(tmp_path):
    project = make_project(tmp_path)
    attrs = {"id": "local_x", "location_code": "local_x", "location_id": "location-node-x",
             "source_key": "location-node:local_x", "background_plan_version": 2,
             "_location_local": True, "место": "New room", "описание": "",
             "промт": GRID_PROMPT}
    spec = actions.card_spec(project, attrs, MEDIA)
    # No accepted views means no auditable panel -> no sheet contract is claimed.
    assert "layout" not in spec
    assert "sheet_panels" not in spec
    assert spec["prompt"].startswith("Arrange exactly four equal camera panels")
    assert "OUTPUT FORMAT" not in spec["prompt"]
    assert len(spec["prompt"]) <= locations.prompt_char_limit()


def test_topdown_required_location_refuses_sheet(tmp_path):
    project = make_project(tmp_path)
    cards = build_cards(tmp_path)
    attrs = {**cards["f27"], "location_topdown_required": True, "_location_override": {"prompt": GRID_PROMPT}}
    with pytest.raises(ValueError, match="top-down"):
        locations.location_spec(project, attrs, media=MEDIA)


def test_long_sheet_prompt_is_deterministically_capped(tmp_path):
    project = make_project(tmp_path)
    long_prompt = GRID_PROMPT + ("Extra detail sentence about the room. " * 400)
    attrs = {**build_cards(tmp_path)["f27"], "_location_override": {"prompt": long_prompt}}
    spec = locations.location_spec(project, attrs, media=MEDIA)
    limit = locations.prompt_char_limit()
    assert len(spec["prompt"]) <= limit
    assert spec["prompt_trim"]["trimmed"] is True
    assert spec["prompt_trim"]["prompt_chars_before"] > limit
    assert spec["prompt_trim"]["prompt_chars"] == len(spec["prompt"])
    assert "PANEL 4 bottom-right" in spec["prompt"]
    assert len(spec["sheet_panels"]) == 4


def test_untrimmable_sheet_prompt_fails_before_paid_request(tmp_path):
    project = make_project(tmp_path)
    untrimmable = (
        "2x2 grid with four equal panels, top-left view, top-right view, bottom-left view.\n\n"
        + ("Long sentence about the location. " * 500)
        + "\n\nPANEL 4 bottom-right: the final view.\n"
    )
    attrs = {**build_cards(tmp_path)["f27"], "_location_override": {"prompt": untrimmable}}
    with pytest.raises(ValueError, match="четырёх панелей"):
        locations.location_spec(project, attrs, media=MEDIA)


def test_one_sheet_file_yields_four_distinct_panels(tmp_path):
    project = make_project(tmp_path)
    path = tmp_path / "backgrounds/f27.png"
    path.parent.mkdir(parents=True)
    sheet_image().save(path)
    sheet = sheet_reference("f27", path)
    crops = {}
    for number in range(1, 5):
        crop, panel = refs.location_panel_reference(project, sheet, f"v{number:02d}")
        assert crop.is_file() and crop != path
        assert crop.parent == tmp_path / ".cache" / "image_prompt_v2"
        assert panel["panel"] == number
        assert panel["position"] == locations.POSITIONS[number - 1]
        with Image.open(crop) as image:
            assert image.size == (400, 200)
            assert image.convert("RGB").getpixel((10, 10)) == PANEL_COLORS[number - 1]
        crops[number] = crop
        again, _ = refs.location_panel_reference(project, sheet, f"v{number:02d}")
        assert again == crop
    assert len({crop.read_bytes() for crop in crops.values()}) == 4
    with pytest.raises(ImagePromptV2Error, match="no single panel"):
        refs.location_panel_reference(project, sheet, "v99")
    padded = {**sheet, "sheet_panels": [*sheet["sheet_panels"][:3],
                                        {**sheet["sheet_panels"][3], "view_id": "v05", "repeated_padding": True}]}
    with pytest.raises(ImagePromptV2Error, match="padding"):
        refs.location_panel_reference(project, padded, "v05")
    with pytest.raises(ImagePromptV2Error, match="not an audited 2x2 sheet"):
        refs.location_panel_reference(project, {"location_code": "f27", "path": str(path)}, "v01")


def test_manifest_and_single_view_prompt_use_the_audited_panel(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    attrs = {**build_cards(tmp_path)["f27"], "_location_override": {"prompt": GRID_PROMPT}}
    monkeypatch.setattr(locations, "media_settings", lambda _project: dict(MEDIA))
    monkeypatch.setattr(backgrounds_render, "project_style", lambda _project: ("test", "", "test"))
    spec = locations.location_spec(project, attrs)
    path = write_sheet(spec)
    info = locations._manifest_info(spec, Path(spec["manifest"]))
    assert info is not None and info["layout"] == "2x2"
    assert [row["view_id"] for row in info["sheet_panels"]] == ["v01", "v02", "v03", "v04"]
    assert info["render_contract"] == locations.SHEET_REFERENCE_CONTRACT
    assert json.loads(Path(spec["manifest"]).read_text(encoding="utf-8"))["purpose"] == locations.TOPDOWN_PURPOSE
    ready = reference.reference_info(project, attrs, spec=spec)
    assert ready["ready"] is True and ready["layout"] == "2x2"
    assert Path(ready["path"]) == path
    prompt = reference.single_view_prompt(project, attrs, "v02")
    assert prompt["panel"] == {"panel": 2, "position": "top-right", "view_id": "v02", "repeated_padding": False}
    panel_path = Path(prompt["layout_reference"]["path"])
    assert panel_path != path and panel_path.parent.name == "image_prompt_v2"
    with Image.open(panel_path) as image:
        assert image.convert("RGB").getpixel((10, 10)) == PANEL_COLORS[1]
    assert "ONE PANEL OF THIS LOCATION" in prompt["prompt"]
    assert "ACCEPTED SINGLE CAMERA VIEW" in prompt["prompt"]


def test_published_topdown_contract_is_not_satisfied_by_a_sheet(tmp_path):
    project = make_project(tmp_path)
    attrs = build_cards(tmp_path)["f27"]
    sheet_attrs = {**attrs, "_location_override": {"prompt": GRID_PROMPT}}
    sheet_spec = locations.location_spec(project, sheet_attrs, media=MEDIA)
    path = write_sheet(sheet_spec)
    project.meta = {"published_location_references": {"f27": {
        "manifest": str(sheet_spec["manifest"]), "path": str(path), "key": sheet_spec["key"],
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "passport_sha256": sheet_spec["passport_sha256"], "source_key": sheet_spec["source_key"],
    }}}
    topdown_spec = reference.reference_spec(project, attrs, media_settings=MEDIA)
    with pytest.raises(ValueError, match="не соответствует текущему промпту"):
        reference.reference_info(project, attrs, spec=topdown_spec)


@pytest.mark.asyncio
async def test_gallery_exposes_sheet_audit_and_keeps_legacy_single(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    monkeypatch.setattr(locations, "media_settings", lambda _project: dict(MEDIA))
    cards = build_cards(tmp_path, codes=("f27", "f02"))
    sheet_attrs = {**cards["f27"], "_location_override": {"prompt": GRID_PROMPT}}
    sheet_spec = locations.location_spec(project, sheet_attrs, media=MEDIA)
    write_sheet(sheet_spec)
    write_legacy(project, cards["f02"])
    monkeypatch.setattr(locations, "load_locations",
                        AsyncMock(return_value={"f27": sheet_attrs, "f02": cards["f02"]}))
    gallery = await locations.gallery(None, project)
    items = {item["code"]: item for item in gallery["items"]}
    sheet = items["f27"]
    assert sheet["exists"] is True and sheet["layout"] == "2x2"
    assert sheet["sheet_code"] == "f27"
    assert [row["position"] for row in sheet["panels"]] == list(locations.POSITIONS)
    assert [row["view_id"] for row in sheet["panels"]] == ["v01", "v02", "v03", "v04"]
    assert all(row["repeated_padding"] is False for row in sheet["panels"])
    assert sheet["sheets"] == [{"sheet_code": "f27", "panels": sheet["panels"]}]
    assert sheet["preview_url"].startswith("/api/files?")
    legacy = items["f02"]
    assert "layout" not in legacy and "panels" not in legacy
    assert legacy["exists"] is True and legacy["stale"] is False


@pytest.mark.asyncio
async def test_oversized_prompt_never_reaches_the_paid_request(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    attrs = {**build_cards(tmp_path)["f27"], "_location_override": {"prompt": GRID_PROMPT}}
    spec = locations.location_spec(project, attrs, media=MEDIA)
    spec = {**spec, "prompt": "x" * (locations.prompt_char_limit() + 1)}
    generate = AsyncMock()
    monkeypatch.setattr("app.services.outsee_retry.generate_image_with_retries", generate)
    with pytest.raises(ValueError, match="платный запрос не отправлен"):
        await locations._render_location(None, project, spec, retry_run=None)
    generate.assert_not_awaited()


def test_background_prompt_attaches_approved_sheet_and_keeps_legacy_text_without_one(
    tmp_path, monkeypatch,
):
    project = make_project(tmp_path)
    monkeypatch.setattr(locations, "media_settings", lambda _project: dict(MEDIA))
    monkeypatch.setattr(backgrounds_render, "_background_media_settings", lambda _project: dict(MEDIA))
    monkeypatch.setattr(backgrounds_render, "project_style", lambda _project: ("test", "", "test"))
    attrs = {**build_cards(tmp_path)["f27"], "_location_override": {"prompt": GRID_PROMPT}}
    spec = locations.location_spec(project, attrs, media=MEDIA)
    path = write_sheet(spec)
    project.meta = {"published_location_references": {"f27": {
        "manifest": str(spec["manifest"]), "path": str(path), "key": spec["key"],
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "passport_sha256": spec["passport_sha256"], "source_key": spec["source_key"],
    }}}
    # A background row of one sheet: four panels, one accepted location sheet.
    row = {**attrs, "background_sheet_version": 1, "sheet_number": 1,
           "sheet_panels": spec["sheet_panels"], "source_view_ids": spec["source_view_ids"]}
    info = backgrounds_render.build_background_prompt(project, row)
    assert info["layout_reference"]["ready"] is True
    assert Path(info["layout_reference"]["path"]) == path
    assert info["layout_reference"]["layout"] == "2x2"
    assert "ATTACHED IMAGE 1 IS THE APPROVED 2x2 LOCATION REFERENCE SHEET" in info["prompt"]
    assert "Do NOT copy the reference sheet's grid" in info["prompt"]
    # The clay-proxy contract must not describe an accepted textured sheet.
    assert "UNTEXTURED TECHNICAL GEOMETRY PROXY" not in info["prompt"]
    # A new reference has to change the fingerprint, otherwise Фоны never redraw.
    cfg = backgrounds_render._background_media_settings(project)
    with_reference = backgrounds_render.prompt_fingerprint(
        info["prompt"], info.get("style") or "", info["layout_reference"], cfg)
    without_reference = backgrounds_render.prompt_fingerprint(
        info["prompt"], info.get("style") or "", {}, cfg)
    assert with_reference != without_reference

    # No ready reference: the historical text-only prompt, no crash, no fake attachment.
    project.meta = {}
    path.unlink()
    Path(spec["manifest"]).unlink()
    legacy = backgrounds_render.build_background_prompt(project, row)
    assert legacy["layout_reference"] == {}
    assert "ATTACHED IMAGE 1 IS THE APPROVED 2x2" not in legacy["prompt"]
    assert "UNTEXTURED TECHNICAL GEOMETRY PROXY" in legacy["prompt"]
