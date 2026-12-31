"""Parity with outsee.io/image UI (gpt-image-2 etc.) — slugs, res map, errors."""

from __future__ import annotations

import pytest

from app.bots.outsee import (
    _OUTSEE_LENGTH_MARKERS,
    _OUTSEE_MODERATION_MARKERS,
    OutseePromptTooLongError,
    _outsee_failure_kind,
    _quality_selectors,
    _raise_outsee_failure,
)
from app.generation_options import (
    IMAGE_GENERATORS_BY_ID,
    IMAGE_RESOLUTIONS_BY_GENERATOR,
    allowed_image_resolution_ids,
    clamp_image_resolution_id,
)


def test_outsee_image_model_slugs_match_live_ui() -> None:
    """Slug'и из outsee JS (июль 2026), не «интуитивные» с дефисами."""
    expected = {
        "gpt_image_2": "gpt-image-2",
        "nano_banana_2": "nano-banana-2",
    }
    for gid, slug in expected.items():
        assert IMAGE_GENERATORS_BY_ID[gid].outsee_slug == slug
    # Убраны из опций (нет в живом /api/v1/models): подмены быть не должно.
    for gid in ("nano_banana_2_lite", "nano_banana_pro", "nano_banana_fast"):
        assert gid not in IMAGE_GENERATORS_BY_ID, gid


def test_gpt_image_2_resolutions() -> None:
    assert allowed_image_resolution_ids("gpt_image_2") == ("1k", "2k", "4k")
    assert clamp_image_resolution_id("gpt_image_2", "4k") == "4k"
    assert clamp_image_resolution_id("gpt_image_1_5", "4k") == "2k"
    assert clamp_image_resolution_id("nano_banana_2", "4k") == "2k"
    assert "4k" not in IMAGE_RESOLUTIONS_BY_GENERATOR["nano_banana_2"]


def test_selected_hero_4k_resolution_is_not_silently_lowered() -> None:
    from types import SimpleNamespace

    from app.services.vibecode_catalog import resolve_node_media_settings

    project = SimpleNamespace(
        meta={
            "canvas_graph": {
                "nodes": [
                    {
                        "id": "n_hero_2",
                        "type": "hero",
                        "data": {
                            "modelId": "gpt-image-2",
                            "imageResolution": "4K",
                            "imageQuality": "high",
                            "aspectRatio": "9:16",
                        },
                    }
                ],
                "edges": [],
            }
        },
        image_generator="gpt_image_2",
        image_resolution="2k",
        image_quality="medium",
        aspect_ratio="9_16",
    )
    media = resolve_node_media_settings(project, node_type="hero")
    assert media["resolution_id"] == "4k"


def test_gpt_image_2_4k_size_uses_4k_budget() -> None:
    from app.bots import pay52_images

    assert pay52_images.size_for_aspect("9:16", resolution="4K") == "2160x3840"
    assert pay52_images.size_for_aspect("16:9", resolution="4K") == "3840x2160"


def test_seedream_55_generator_is_available() -> None:
    assert IMAGE_GENERATORS_BY_ID["seedream_5_5"].outsee_slug == "seedream-5.5"
    assert allowed_image_resolution_ids("seedream_5_5") == ("1k", "2k")


def test_gemini_nano_banana_3_generator_is_available() -> None:
    assert IMAGE_GENERATORS_BY_ID["gemini_nano_banana_3"].outsee_slug == "gemini-nano-banana-3"
    assert allowed_image_resolution_ids("gemini_nano_banana_3") == ("1k", "2k")


def test_locations_and_backgrounds_expose_image_models() -> None:
    from app.services import node_edit as ne

    assert ne.model_kind_for_type("locations") == ne.KIND_IMAGE
    assert ne.model_kind_for_type("backgrounds") == ne.KIND_IMAGE
    image_ids = {m["id"] for m in ne.allowed_models(ne.KIND_IMAGE)}
    assert {"seedream-5.5", "gemini-nano-banana-3"} <= image_ids


def test_prompt_too_long_banner_is_length() -> None:
    assert "промпт слишком длинный" in _OUTSEE_LENGTH_MARKERS
    assert _outsee_failure_kind("Промпт слишком длинный") == "length"
    with pytest.raises(OutseePromptTooLongError):
        _raise_outsee_failure(
            text="Промпт слишком длинный",
            gen_id="abc",
            elapsed=2.0,
            in_result=False,
            prompt_len=5000,
        )


def test_outsee_moderation_copy_from_ui() -> None:
    text = (
        "Ваш текстовый запрос содержит запрещённые слова и не прошёл модерацию. "
        "Попробуйте переформулировать описание"
    )
    assert _outsee_failure_kind(text) == "moderation"
    assert any("запрещ" in m for m in _OUTSEE_MODERATION_MARKERS)


def test_quality_selectors_include_data_value() -> None:
    sels = _quality_selectors("Среднее")
    assert any("data-value='medium'" in s for s in sels)
    assert any("Среднее" in s for s in sels)
