import base64
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from app.bots import pay52_images
from app.settings import settings


@pytest.mark.asyncio
async def test_pay52_refs_go_to_host_then_json_images(tmp_path, monkeypatch):
    image_path = tmp_path / "ref.png"
    Image.new("RGB", (16, 16), "red").save(image_path)
    raw = image_path.read_bytes()
    captured = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            captured.append((url, kwargs))
            return httpx.Response(
                200,
                json={"data": [{"b64_json": base64.b64encode(raw).decode()}]},
            )

    monkeypatch.setattr(settings, "pay52_refs_via_hosting", True)
    monkeypatch.setattr(pay52_images.httpx, "AsyncClient", Client)
    monkeypatch.setattr(pay52_images, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(
        pay52_images,
        "_host_ref_urls",
        AsyncMock(return_value=["https://files.catbox.moe/ref.png"]),
    )

    result, _ = await pay52_images._post_once(
        prompt="sample fixed; four views",
        payload_size="1536x1024",
        model_slug="gpt-image-2",
        quality="medium",
        refs=[image_path],
        timeout=60,
    )

    assert result == raw
    assert len(captured) == 1
    url, kwargs = captured[0]
    assert url.endswith("/images/edits")
    assert kwargs["json"]["images"] == ["https://files.catbox.moe/ref.png"]
    assert kwargs["json"]["model"]
    assert "files" not in kwargs
    assert "data" not in kwargs


@pytest.mark.asyncio
async def test_pay52_refs_fall_back_to_multipart_when_hosting_fails(tmp_path, monkeypatch):
    image_path = tmp_path / "ref.png"
    Image.new("RGB", (16, 16), "red").save(image_path)
    raw = image_path.read_bytes()
    captured = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            captured.append((url, kwargs))
            return httpx.Response(
                200,
                json={"data": [{"b64_json": base64.b64encode(raw).decode()}]},
            )

    monkeypatch.setattr(settings, "pay52_refs_via_hosting", True)
    monkeypatch.setattr(pay52_images.httpx, "AsyncClient", Client)
    monkeypatch.setattr(pay52_images, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(
        pay52_images,
        "_host_ref_urls",
        AsyncMock(side_effect=RuntimeError("host is down")),
    )

    result, _ = await pay52_images._post_once(
        prompt="sample fixed; four views",
        payload_size="1536x1024",
        model_slug="gpt-image-2",
        quality="medium",
        refs=[image_path],
        timeout=60,
    )

    assert result == raw
    assert len(captured) == 1
    url, kwargs = captured[0]
    assert url.endswith("/images/edits")
    assert kwargs["files"] == [("image[]", ("ref.png", raw, "image/png"))]
    assert "json" not in kwargs


@pytest.mark.asyncio
async def test_pay52_refs_url_4xx_falls_back_to_multipart(tmp_path, monkeypatch):
    image_path = tmp_path / "ref.png"
    Image.new("RGB", (16, 16), "red").save(image_path)
    raw = image_path.read_bytes()
    captured = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            captured.append((url, kwargs))
            if "json" in kwargs:
                return httpx.Response(422, text="urls are not accepted")
            return httpx.Response(
                200,
                json={"data": [{"b64_json": base64.b64encode(raw).decode()}]},
            )

    monkeypatch.setattr(settings, "pay52_refs_via_hosting", True)
    monkeypatch.setattr(pay52_images.httpx, "AsyncClient", Client)
    monkeypatch.setattr(pay52_images, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(
        pay52_images,
        "_host_ref_urls",
        AsyncMock(return_value=["https://files.catbox.moe/ref.png"]),
    )

    result, _ = await pay52_images._post_once(
        prompt="sample fixed; four views",
        payload_size="1536x1024",
        model_slug="gpt-image-2",
        quality="medium",
        refs=[image_path],
        timeout=60,
    )

    assert result == raw
    assert len(captured) == 2
    assert "json" in captured[0][1]
    assert "files" in captured[1][1]
