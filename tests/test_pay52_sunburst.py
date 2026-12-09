import base64
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from app.bots import pay52_images as pay52
from app.services import media_route, outsee_retry


def png(size):
    buffer = BytesIO()
    Image.new("RGB", size, "brown").save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.parametrize("aspect,level,expected", [
    ("16:9", "2K", "2560x1440"), ("9:16", "2K", "1440x2560"),
    ("1:1", "2K", "2048x2048"), ("16:9", "1K", "1280x720"),
])
def test_selected_size_is_not_replaced(aspect, level, expected):
    assert pay52.native_aspect(aspect) == aspect
    assert pay52.size_for_aspect(aspect, resolution=level) == expected


@pytest.mark.parametrize("aspect", ["3:2", "2:3", "4:3", "3:4", "21:9", "5:4", "4:5"])
def test_other_selected_ratios_remain_exact(aspect):
    width, height = map(int, pay52.size_for_aspect(aspect, resolution="2K").split("x"))
    a, b = map(int, aspect.split(":"))
    assert width * b == height * a
    assert width % 16 == height % 16 == 0


def test_sunburst_route_does_not_fall_back_when_key_missing(monkeypatch):
    monkeypatch.setattr(media_route.settings, "pay52_gpt_image_key", "")
    monkeypatch.setattr(media_route.settings, "image_provider", "outsee")
    assert media_route.image_provider_for("gpt-image-2.6-sunburst") == "pay52"
    assert pay52.api_model_for("gpt-image-2.6-sunburst") == "gpt-image-2.6-sunburst"
    assert pay52.api_model_for("gpt-image-2") == "gpt-image-2"


@pytest.mark.asyncio
@pytest.mark.parametrize("quality", ["low", "medium", "high"])
@pytest.mark.parametrize("reference_as_string", [False, True])
async def test_wrapper_delivers_exact_model_resolution_quality_and_reference(tmp_path, monkeypatch, quality, reference_as_string):
    reference = tmp_path / "reference.png"
    reference.write_bytes(png((64, 48)))
    raw_reference = reference.read_bytes()
    output = tmp_path / "result.png"
    captured = []
    response_bytes = png((2560, 1440))

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            captured.append((url, kwargs))
            return httpx.Response(200, json={"quality": quality, "size": "2560x1440", "data": [
                {"b64_json": base64.b64encode(response_bytes).decode()}]})

    monkeypatch.setattr(pay52.httpx, "AsyncClient", Client)
    monkeypatch.setattr(pay52, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(media_route, "image_provider_for", lambda slug: "pay52")
    result = await outsee_retry.generate_image_with_retries(None, None, prompt="Full four-panel prompt",
        out_path=output, model_slug="gpt-image-2.6-sunburst", aspect_ratio="16:9", resolution="2K",
        quality=quality, reference_image=str(reference) if reference_as_string else reference, preserve_prompt=True,
        max_attempts_per_prompt=1, gpt_rewrite=False)
    assert result.file_path == output
    assert output.read_bytes() == response_bytes
    assert len(captured) == 1
    url, request = captured[0]
    assert url.endswith("/images/edits")
    assert request["data"]["model"] == "gpt-image-2.6-sunburst"
    assert request["data"]["size"] == "2560x1440"
    assert request["data"]["quality"] == quality
    assert request["data"]["prompt"] == "Full four-panel prompt"
    assert request["files"] == [("image[]", ("reference.png", raw_reference, "image/png"))]


@pytest.mark.asyncio
async def test_wrong_return_size_keeps_old_file(tmp_path, monkeypatch):
    output = tmp_path / "existing.png"
    output.write_bytes(b"previous-image")
    post = AsyncMock(return_value=(png((2048, 2048)), ""))
    monkeypatch.setattr(pay52, "_post_once", post)
    with pytest.raises(RuntimeError, match="не принято"):
        await pay52.generate_image("four panels", output, model_slug="gpt-image-2.6-sunburst",
            aspect_ratio="16:9", resolution="2K", quality="high", moderation_retry=False)
    assert output.read_bytes() == b"previous-image"
    assert output.with_name("existing.png.rejected").read_bytes() == png((2048, 2048))
    assert post.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {"size": "2K"}, {"size": "1536x1024"}, {"resolution": "4K"}, {"quality": "unknown"},
    {"reference_images": [Path("no-such-reference.png")]},
    {"resolution": "2K", "size": "1280x720"},
    {"resolution": "4K", "size": "2560x1440"},
])
async def test_invalid_settings_and_missing_reference_never_submit(tmp_path, monkeypatch, kwargs):
    post = AsyncMock()
    monkeypatch.setattr(pay52, "_post_once", post)
    with pytest.raises(ValueError):
        await pay52.generate_image("four panels", tmp_path / "result.png",
            model_slug="gpt-image-2.6-sunburst", aspect_ratio="16:9", **kwargs)
    post.assert_not_awaited()


@pytest.mark.asyncio
async def test_locations_accept_actual_pixels_without_response_gates(tmp_path, monkeypatch):
    output = tmp_path / "location.png"
    raw = png((2560, 1441))
    post = AsyncMock(return_value=(raw, ""))
    monkeypatch.setattr(pay52, "_post_once", post)
    result = await pay52.generate_image("location", output, model_slug="gpt-image-2",
        aspect_ratio="16:9", resolution="2K", quality="medium", moderation_retry=False,
        validate_response=False)
    assert result.file_path == output
    assert output.read_bytes() == raw
    assert post.await_count == 1
    assert post.await_args.kwargs["validate_response"] is False
