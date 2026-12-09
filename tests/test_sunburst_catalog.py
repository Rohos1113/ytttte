"""Offline catalog/node contract for exact Sunburst selection; no paid calls."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest

from app import generation_options as options
from app.services import vibecode_catalog as catalog

MODEL = "gpt-image-2.6-sunburst"
GENERATOR = "gpt_image_2_6_sunburst"


@pytest.fixture(autouse=True)
def _offline_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import media_route, text_llm_catalog

    def no_network(*_args, **_kwargs):
        raise AssertionError("Sunburst catalog tests must not make network requests")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(httpx.AsyncClient, "send", no_network)
    monkeypatch.setattr(text_llm_catalog, "prefer_active_text_provider", lambda mid: mid)
    monkeypatch.setattr(media_route, "image_provider_for", lambda _mid: "pay52")


def _project(*, node_data: dict | None = None, node_type: str = "backgrounds", **overrides):
    data = {"modelId": MODEL} if node_data is None else dict(node_data)
    values = {
        "meta": {"canvas_graph": {"nodes": [{"id": "n_backgrounds", "type": node_type, "data": data}], "edges": []}},
        "image_generator": "nano_banana_2",
        "image_resolution": "2k",
        "image_quality": None,
        "aspect_ratio": "16_9",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_sunburst_is_an_exact_generator_in_the_project_wizard() -> None:
    choice = options.IMAGE_GENERATORS_BY_ID[GENERATOR]
    assert choice.outsee_slug == MODEL
    assert "Sunburst" in choice.label
    assert options.is_gpt_image_generator(GENERATOR)
    quality_question = options._QUESTIONS_BY_FIELD["image_quality"]
    assert not quality_question.skip_if(SimpleNamespace(image_generator=GENERATOR))
    assert [q.id for q in quality_question.choices] == ["low", "medium", "high"]
    assert options.DEFAULTS["image_quality"] == "medium"


@pytest.mark.parametrize("resolution", ["1k", "2k", "1K", "2K"])
def test_sunburst_resolution_preserves_supported_values(resolution: str) -> None:
    assert options.allowed_image_resolution_ids(GENERATOR) == ("1k", "2k")
    assert options.clamp_image_resolution_id(GENERATOR, resolution) == resolution.lower()


@pytest.mark.parametrize("resolution", ["4k", "8k", "unknown", "2560x1440"])
def test_sunburst_does_not_silently_clamp_unsupported_resolution(resolution: str) -> None:
    with pytest.raises(ValueError, match="unsupported resolution"):
        options.clamp_image_resolution_id(GENERATOR, resolution)


def test_legacy_non_gpt_resolution_clamping_is_not_changed() -> None:
    assert options.clamp_image_resolution_id("gpt_image_1_5", "4k") == "2k"
    assert options.clamp_image_resolution_id("nano_banana_2", "4k") == "2k"


@pytest.mark.parametrize("resolution", ["4k", "8k", "unknown"])
def test_gpt_image_2_also_rejects_unsupported_resolution(resolution: str) -> None:
    with pytest.raises(ValueError, match="unsupported resolution"):
        options.clamp_image_resolution_id("gpt_image_2", resolution)


@pytest.mark.parametrize("quality", ["low", "medium", "high", "auto"])
def test_sunburst_quality_uses_api_quality_not_complexity(quality: str) -> None:
    assert options.resolve_image_quality_slug(GENERATOR, quality) == quality
    project = _project(node_data={"modelId": MODEL, "imageQuality": quality, "complexity": "high"})
    media = catalog.resolve_node_media_settings(project, node_type="backgrounds")
    assert media["quality_id"] == media["quality_slug"] == quality
    assert "complexity" not in media


def test_sunburst_quality_defaults_to_medium_only_when_not_selected() -> None:
    media = catalog.resolve_node_media_settings(_project(), node_type="backgrounds")
    assert media["quality_id"] == media["quality_slug"] == "medium"
    assert options.resolve_image_quality_slug(GENERATOR) == "medium"
    project = _project(image_quality="low")
    assert catalog.resolve_node_media_settings(project, node_type="backgrounds")["quality_slug"] == "low"


@pytest.mark.parametrize("quality", ["ultra", "max", "complexity", "Высокое"])
def test_sunburst_rejects_unknown_quality_instead_of_ignoring_it(quality: str) -> None:
    project = _project(node_data={"modelId": MODEL, "imageQuality": quality})
    with pytest.raises(ValueError, match="unsupported quality"):
        catalog.resolve_node_media_settings(project, node_type="backgrounds")


def test_dynamic_catalog_contains_sunburst_without_snapshot_or_fake_price() -> None:
    payload = catalog.grouped_catalog(raw_models=[])
    model = next(row for row in payload["models"] if row["id"] == MODEL)
    assert model["api_model"] == MODEL
    assert model["image_generator"] == GENERATOR
    assert model["kind"] == "image"
    assert model["vendor"] == "images"
    assert model["provider"] == "pay52"
    assert model["resolution"] == "1K/2K"
    assert "usd_per_image" not in model["pricing"]
    image_tab = next(v for v in payload["vendors"] if v["id"] == "images")
    assert model in image_tab["models"]
    assert "backgrounds" in catalog.IMAGE_NODE_TYPES
    assert catalog.default_model_id_for_node_type("backgrounds") == catalog.DEFAULT_IMAGE_MODEL_ID


def test_dynamic_catalog_prefers_exact_image_metadata_over_stale_duplicate() -> None:
    rows = catalog.models_for_channel(raw_models=[{"id": MODEL, "is_image": False, "display_name": "stale"}])
    matches = [row for row in rows if row["id"] == MODEL]
    assert len(matches) == 1
    assert matches[0]["kind"] == "image"
    assert matches[0]["image_generator"] == GENERATOR


def test_selected_background_node_keeps_sunburst_and_overrides_project_model() -> None:
    project = _project(node_data={"modelId": "gpt-image-2", "config": {"modelId": MODEL}})
    choice = catalog.resolve_node_choice(project.meta, node_key="n_backgrounds", node_type="backgrounds")
    assert choice is not None
    assert choice["id"] == choice["api_model"] == MODEL
    assert choice["image_generator"] == GENERATOR
    assert catalog.effective_image_generator_id(project, node_type="backgrounds") == GENERATOR


@pytest.mark.parametrize("aspect", ["16:9", "9:16", "3:2", "2:3", "1:1", "4:3", "3:4", "21:9", "5:4", "4:5"])
def test_selected_sunburst_aspect_is_preserved(aspect: str) -> None:
    project = _project(node_data={"modelId": MODEL, "aspectRatio": aspect, "imageResolution": "2K"})
    before = deepcopy(project.meta)
    media = catalog.resolve_node_media_settings(project, node_key="n_backgrounds", node_type="backgrounds")
    assert media["image_generator_id"] == GENERATOR
    assert media["aspect_slug"] == aspect
    assert media["aspect_id"] == aspect.replace(":", "_")
    assert media["resolution_slug"] == "2K"
    assert project.meta == before
    assert project.image_generator == "nano_banana_2"


@pytest.mark.parametrize("aspect", ["16_9", "16x9", "16х9", " 16 : 9 "])
def test_sunburst_aspect_notation_is_normalized_without_changing_ratio(aspect: str) -> None:
    project = _project(node_data={"modelId": MODEL, "aspectRatio": aspect})
    media = catalog.resolve_node_media_settings(project, node_type="backgrounds")
    assert media["aspect_id"] == "16_9"
    assert media["aspect_slug"] == "16:9"


def test_old_pay52_gpt_image_2_does_not_rewrite_widescreen_to_three_two() -> None:
    project = _project(node_data={"modelId": "gpt-image-2", "aspectRatio": "16:9"})
    media = catalog.resolve_node_media_settings(project, node_type="backgrounds")
    assert media["image_generator_id"] == "gpt_image_2"
    assert media["aspect_slug"] == "16:9"


def test_gpt_image_2_rejects_invalid_aspect_instead_of_using_default() -> None:
    project = _project(node_data={"modelId": "gpt-image-2", "aspectRatio": "10:7"})
    with pytest.raises(ValueError, match="unsupported aspect"):
        catalog.resolve_node_media_settings(project, node_type="backgrounds")


def test_gpt_image_2_rejects_invalid_quality_instead_of_omitting_it() -> None:
    project = _project(node_data={"modelId": "gpt-image-2", "imageQuality": "ultra"})
    with pytest.raises(ValueError, match="unsupported quality"):
        catalog.resolve_node_media_settings(project, node_type="backgrounds")
    assert options.resolve_image_quality_slug("gpt_image_2", "auto") == "auto"


def test_sunburst_rejects_unknown_aspect_instead_of_using_project_default() -> None:
    project = _project(node_data={"modelId": MODEL, "aspectRatio": "10:7"})
    with pytest.raises(ValueError, match="unsupported aspect"):
        catalog.resolve_node_media_settings(project, node_type="backgrounds")


def test_sunburst_unknown_node_model_cannot_fall_back_to_project() -> None:
    project = _project(node_data={"modelId": MODEL + "-unknown"})
    with pytest.raises(ValueError, match="no model fallback"):
        catalog.effective_image_generator_id(project, node_type="backgrounds")


def test_sunburst_missing_catalog_entry_cannot_fall_back_to_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(catalog, "find_model", lambda *_args, **_kwargs: None)
    with pytest.raises(ValueError, match="no model fallback"):
        catalog.effective_image_generator_id(_project(), node_type="backgrounds")


def test_project_sunburst_selection_works_without_canvas_node() -> None:
    project = _project(meta={}, image_generator=GENERATOR)
    media = catalog.resolve_node_media_settings(project, node_type="backgrounds")
    assert media["image_generator_id"] == GENERATOR
    assert media["quality_slug"] == "medium"
    assert media["resolution_slug"] == "2K"
    assert media["aspect_slug"] == "16:9"
