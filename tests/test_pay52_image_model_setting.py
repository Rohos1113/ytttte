from __future__ import annotations

import asyncio
import base64

import httpx
import pytest

from app.bots import pay52_images
from app.settings import settings


@pytest.mark.parametrize("aspect,sizes", [
    ("1:1", ("1024x1024", "2048x2048", "2880x2880")),
    ("9:16", ("864x1536", "1152x2048", "2160x3840")),
    ("16:9", ("1536x864", "2048x1152", "3840x2160")),
    ("3:4", ("768x1024", "1536x2048", "2448x3264")),
    ("4:3", ("1024x768", "2048x1536", "3264x2448")),
    ("4:5", ("1024x1280", "1792x2240", "2560x3200")),
    ("5:4", ("1280x1024", "2240x1792", "3200x2560")),
    ("2:3", ("1024x1536", "1536x2304", "2304x3456")),
    ("3:2", ("1536x1024", "2304x1536", "3456x2304")),
    ("1:2", ("768x1536", "1280x2560", "1920x3840")),
    ("2:1", ("1536x768", "2560x1280", "3840x1920")),
    ("3:7", ("672x1568", "1344x3136", "1632x3808")),
    ("7:3", ("1568x672", "3136x1344", "3808x1632")),
    ("1:3", ("512x1536", "1024x3072", "1280x3840")),
    ("3:1", ("1536x512", "3072x1024", "3840x1280")),
])
def test_provider_size_enum(aspect, sizes) -> None:
    for level, expected in zip(("1K", "2K", "4K"), sizes, strict=True):
        assert pay52_images.size_for_aspect(aspect, resolution=level) == expected


def test_pay52_default_gpt_image_model_uses_env_setting(monkeypatch) -> None:
    monkeypatch.setattr(settings, "pay52_gpt_image_model", "gpt-image-2.6-sunburst")
    assert pay52_images.api_model_for(None) == "gpt-image-2.6-sunburst"
    assert pay52_images.api_model_for("gpt-image-2") == "gpt-image-2.6-sunburst"
    assert pay52_images.api_model_for("gpt-image-2-4k") == "gpt-image-2.6-sunburst"


@pytest.mark.parametrize("resolution,expected", [
    ("1K", "gpt-image-2.6-sunburst"),
    ("2K", "gpt-image-2.6-sunburst-2k"),
    ("4K", "gpt-image-2.6-sunburst-4k"),
    (None, "gpt-image-2.6-sunburst"),
])
def test_pay52_gpt_image_model_uses_resolution_tier(monkeypatch, resolution, expected) -> None:
    monkeypatch.setattr(settings, "pay52_gpt_image_model", "gpt-image-2.6-sunburst")
    assert pay52_images.api_model_for("gpt-image-2", resolution=resolution) == expected


@pytest.mark.parametrize("configured,resolution,expected", [
    ("gpt-image-2.6-sunburst-2k", "2K", "gpt-image-2.6-sunburst-2k"),
    ("gpt-image-2.6-sunburst-2k", "4K", "gpt-image-2.6-sunburst-4k"),
    ("gpt-image-2.5", "2K", "gpt-image-2.5"),
    ("gpt-image-2", "4K", "gpt-image-2"),
])
def test_pay52_only_sunburst_has_resolution_suffixes(monkeypatch, configured, resolution, expected) -> None:
    monkeypatch.setattr(settings, "pay52_gpt_image_model", configured)
    assert pay52_images.api_model_for("gpt-image-2", resolution=resolution) == expected


def test_pay52_explicit_image_model_is_not_overridden(monkeypatch) -> None:
    monkeypatch.setattr(settings, "pay52_gpt_image_model", "gpt-image-2.6-sunburst")
    assert pay52_images.api_model_for("gpt-image-2.5-sunburst") == "gpt-image-2.5-sunburst"


def test_pay52_new_models_use_their_own_keys(monkeypatch) -> None:
    monkeypatch.setattr(settings, "pay52_seedream_key", "seedream-key")
    monkeypatch.setattr(settings, "pay52_banana_key", "banana-key")
    monkeypatch.setattr(settings, "pay52_gpt_image_key", "gpt-key")
    assert pay52_images.api_model_for("seedream-5.5") == "doubao-seedream-5.5"
    assert pay52_images.api_model_for("gemini-nano-banana-3") == "gemini-nano-banana-3"
    assert pay52_images._key_for("seedream-5.5") == "seedream-key"
    assert pay52_images._key_for("nano-banana-3") == "banana-key"
    assert pay52_images._key_for("gemini-nano-banana-3") == "banana-key"


@pytest.mark.asyncio
async def test_gpt_image_requests_run_in_parallel_per_key(monkeypatch) -> None:
    monkeypatch.setattr(settings, "pay52_gpt_image_key", "serial-key")
    active = 0
    peak = 0

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            active -= 1
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"x" * 64).decode()}]})

    monkeypatch.setattr(pay52_images.httpx, "AsyncClient", Client)
    monkeypatch.setattr(pay52_images, "_headers", lambda **kwargs: {})
    await asyncio.gather(
        *(
            pay52_images._post_once(
                prompt="same prompt",
                payload_size="1152x2048",
                model_slug="gpt-image-2",
                resolution="2K",
                quality="high",
                refs=[],
                timeout=1,
                validate_response=False,
            )
            for _ in range(2)
        )
    )
    assert peak == 2


@pytest.mark.asyncio
async def test_pay52_flex_models_use_aspect_size_and_ignore_quality(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "pay52_seedream_key", "seedream-key")
    monkeypatch.setattr(settings, "pay52_banana_key", "banana-key")
    raw = b"\x89PNG\r\n\x1a\n" + b"x" * 100
    sent: dict = {}

    async def fake_post_once(**kwargs):
        sent.update(kwargs)
        return raw, ""

    monkeypatch.setattr(pay52_images, "_post_once", fake_post_once)
    for slug in ("seedream-5.5", "gemini-nano-banana-3"):
        sent.clear()
        out = tmp_path / f"{slug}.png"
        await pay52_images.generate_image(
            "a red mug",
            out,
            model_slug=slug,
            aspect_ratio="9:16",
            resolution="2K",
            quality="high",
            moderation_retry=False,
        )
        assert sent["payload_size"] == "1152x2048"
        assert sent["resolution"] == "2K"
        assert sent["model_slug"] == slug
        assert sent["quality"] is None
        assert out.is_file()
