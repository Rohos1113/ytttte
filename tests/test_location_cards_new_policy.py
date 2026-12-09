"""New location cards: no legacy prompt rewriting or invented compass metadata."""
from types import SimpleNamespace

import pytest

from app.services.plan_cinema import location_card_actions as actions
from app.services.plan_cinema import locations_render as locations


@pytest.fixture
def local(tmp_path):
    return SimpleNamespace(data_dir=tmp_path, meta={}), {
        "_location_local": True, "location_code": "local_test", "location_id": "room",
        "source_key": "local:test", "место": "Room", "описание": "A red table by a blue door.",
        "промт": "", "_location_override": {},
    }


def test_new_local_card_builds_colored_opposite_views(local):
    project, attrs = local
    spec = actions.card_spec(project, attrs, {"aspect_slug": "9_16"})
    assert spec["reference_contract"] == "location_opposite_views_v1"
    assert spec["layout"] == "two_views_9x16"
    assert spec["view_orientations"] == {"upper": "north", "lower": "south"}
    assert spec["prompt"] and "red table" in spec["prompt"]
    assert "clay" not in spec["prompt"].lower()


@pytest.mark.parametrize("prompt", [
    "Render a 2x2 grid: top-left, top-right, bottom-left, bottom-right.",
    "TOP-DOWN REFERENCE SAMPLE. Uniform neutral light-grey matte clay.",
    "STRICT UNTEXTURED TECHNICAL GEOMETRY PROXY",
])
def test_legacy_card_prompts_rejected_not_silently_rewritten(local, prompt):
    project, attrs = local
    attrs["_location_override"] = {"prompt": prompt}
    with pytest.raises(ValueError, match="(?i)legacy|стар|2.?2|top.down|clay"):
        actions.card_spec(project, attrs, {})


def test_custom_two_view_prompt_is_exact_and_orientation_not_invented(local):
    project, attrs = local
    prompt = "Two opposite perspective views in color. Upper panel: toward the door. Lower panel: reverse view."
    attrs["_location_override"] = {"prompt": prompt}
    spec = actions.card_spec(project, attrs, {})
    assert spec["prompt"] == prompt
    assert spec["layout"] == "two_views_9x16"
    assert spec.get("view_orientations") == {}
    assert spec.get("trimmed") is False


def test_custom_explicit_compass_is_preserved(local):
    project, attrs = local
    prompt = "Two opposite perspective views in color. Upper panel faces east. Lower panel faces west."
    attrs["_location_override"] = {"prompt": prompt}
    spec = actions.card_spec(project, attrs, {})
    assert spec["prompt"] == prompt
    assert spec["view_orientations"] == {"upper": "east", "lower": "west"}


def test_legacy_apply_sheet_contract_rejects_without_new_grid(local):
    _, attrs = local
    with pytest.raises(ValueError, match="(?i)legacy|стар|2.?2"):
        locations.apply_sheet_contract({"prompt": "2x2 top-left top-right bottom-left bottom-right"}, attrs)


def test_approved_negative_legacy_clauses_preserved_verbatim(local):
    project, attrs = local
    prompt = ("EXACTLY TWO horizontal frames stacked vertically: UPPER and LOWER. "
              "Two opposite perspective views in color, separated by 180 degrees. "
              "This is NOT a 2x2 grid, NOT four panels, not top-down, no clay.")
    attrs["_location_override"] = {"prompt": prompt}
    assert actions.card_spec(project, attrs, {})["prompt"] == prompt


def test_arbitrary_custom_text_not_stamped_as_new_contract(local):
    project, attrs = local
    attrs["_location_override"] = {"prompt": "foo"}
    with pytest.raises(ValueError, match="(?i)два|two|контракт"):
        actions.card_spec(project, attrs, {})


@pytest.mark.asyncio
async def test_render_roundtrip_preserves_contract_and_orientations(local, monkeypatch):
    import json
    from pathlib import Path
    from unittest.mock import AsyncMock

    from PIL import Image

    from app.services import node_sheet_check, outsee_retry
    from app.services.plan_cinema import location_artifacts

    project, attrs = local
    project.id = 901
    session = SimpleNamespace()
    cfg = {"aspect_slug": "9_16", "model_slug": "mock", "resolution_slug": "1k", "quality_slug": "low"}
    spec = locations.location_spec(project, attrs, media=cfg)
    calls = []
    async def generate(*args, **kwargs):
        calls.append((args, kwargs))
        assert args == (None, None)
        assert kwargs["gpt_rewrite"] is False and kwargs["preserve_prompt"] is True
        assert kwargs["aspect_ratio"] == "9_16" and kwargs["prompt"] == spec["prompt"]
        Image.new("RGB", (90, 160), "red").save(kwargs["out_path"])
        return SimpleNamespace(file_path=kwargs["out_path"])
    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", generate)
    monkeypatch.setattr(location_artifacts, "record_location_artifact", AsyncMock())
    monkeypatch.setattr(node_sheet_check, "notify_new_image", lambda *args: None)
    monkeypatch.setattr(locations, "load_locations", AsyncMock(return_value={"local_test": attrs}))
    monkeypatch.setattr(locations, "media_settings", lambda p: cfg)
    assert await locations._render_location(session, project, spec, retry_run=None)
    published = project.meta["published_location_references"]["local_test"]
    manifest = json.loads(Path(published["manifest"]).read_text(encoding="utf-8"))
    gallery = await locations.gallery(session, project)
    for record in (manifest, published, gallery["items"][0]):
        assert record["layout"] == "two_views_9x16"
        assert record["view_orientations"] == {"upper": "north", "lower": "south"}
        assert record.get("render_contract") == "location_opposite_views_v1"
    assert gallery["selected_ready"] == 1
    assert not await locations._render_location(session, project, spec, retry_run=None)
    assert len(calls) == 1
