"""S-07: проверка URL и безопасный rehost для Outsee image_url."""

from __future__ import annotations

import socket
from unittest.mock import AsyncMock, patch

import pytest

from app.bots import outsee_http as oh
from app.services import net_guard
from app.services.net_guard import PublicFetchError, UnsafeUrl


def _fake_getaddrinfo(ip: str):
    def _res(host, port, *args, **kwargs):
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port or 443))]

    return _res


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/a.png",
        "http://localhost/a.png",
        "http://10.0.0.5/a.png",
        "http://192.168.1.10/a.png",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/a.png",
        "http://[::ffff:127.0.0.1]/a.png",
        "http://user:pass@8.8.8.8/a.png",
    ],
)
async def test_public_url_rejects_unsafe_targets(url: str) -> None:
    with pytest.raises(oh.OutseeApiError, match="небезопасный URL"):
        await oh.ensure_public_image_url(url)


@pytest.mark.asyncio
async def test_public_url_rejects_host_resolving_to_private(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("10.11.12.13"))
    with pytest.raises(oh.OutseeApiError, match="небезопасный URL"):
        await oh.ensure_public_image_url("https://evil.example/a.png")


@pytest.mark.asyncio
async def test_public_url_passes_validation_and_is_kept(monkeypatch) -> None:
    validate = AsyncMock(return_value="https://cdn.example.com/a.png")
    monkeypatch.setattr(oh, "validate_public_http_url", validate)
    url = "https://cdn.example.com/a.png"
    assert await oh.ensure_public_image_url(url) == url
    validate.assert_awaited_once_with(url)


@pytest.mark.asyncio
async def test_force_rehost_rejects_unsafe_target_without_upload(monkeypatch) -> None:
    with (
        patch("app.bots.yandex_storage.yandex_storage_configured", return_value=True),
        patch.object(oh, "_host_via_yandex", side_effect=AssertionError("no upload")),
    ):
        with pytest.raises(oh.OutseeApiError, match="небезопасный URL"):
            await oh.ensure_public_image_url("http://127.0.0.1/secret.png", force_rehost=True)


@pytest.mark.asyncio
async def test_force_rehost_maps_unsafe_redirect_and_network_errors(monkeypatch) -> None:
    with (
        patch("app.bots.yandex_storage.yandex_storage_configured", return_value=True),
        patch.object(oh, "_host_via_yandex", side_effect=AssertionError("no upload")),
    ):
        monkeypatch.setattr(
            oh,
            "fetch_public_bytes",
            AsyncMock(side_effect=UnsafeUrl("redirect в приватный адрес")),
        )
        with pytest.raises(oh.OutseeApiError, match="небезопасный URL"):
            await oh.ensure_public_image_url("https://cdn.example.com/a.png", force_rehost=True)

        monkeypatch.setattr(
            oh,
            "fetch_public_bytes",
            AsyncMock(side_effect=PublicFetchError("HTTP 500")),
        )
        with pytest.raises(oh.OutseeApiError, match="не скачал исходник"):
            await oh.ensure_public_image_url("https://cdn.example.com/a.png", force_rehost=True)


@pytest.mark.asyncio
async def test_force_rehost_downloads_with_limits_and_uploads(monkeypatch) -> None:
    payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
    fetch = AsyncMock(return_value=(payload, "https://cdn.example.com/a.png", "image/png"))
    monkeypatch.setattr(oh, "fetch_public_bytes", fetch)

    uploaded: dict[str, object] = {}

    async def fake_yandex(_client, raw, mime, filename):
        uploaded.update(raw=raw, mime=mime, filename=filename)
        return "https://storage.yandexcloud.net/vp-frames/ok.png"

    with (
        patch("app.bots.yandex_storage.yandex_storage_configured", return_value=True),
        patch.object(oh, "_host_via_yandex", side_effect=fake_yandex),
    ):
        out = await oh.ensure_public_image_url(
            "https://cdn.example.com/a.png", force_rehost=True
        )

    assert out == "https://storage.yandexcloud.net/vp-frames/ok.png"
    assert uploaded["raw"] == payload
    assert uploaded["mime"] == "image/png"
    kwargs = fetch.await_args.kwargs
    assert kwargs["max_bytes"] == oh._MAX_REHOST_SOURCE_BYTES
    assert kwargs["timeout"] == 90.0


@pytest.mark.asyncio
async def test_force_rehost_short_source_is_rejected(monkeypatch) -> None:
    fetch = AsyncMock(return_value=(b"tiny", "https://cdn.example.com/a.png", "image/png"))
    monkeypatch.setattr(oh, "fetch_public_bytes", fetch)
    with (
        patch("app.bots.yandex_storage.yandex_storage_configured", return_value=True),
        patch.object(oh, "_host_via_yandex", side_effect=AssertionError("no upload")),
    ):
        with pytest.raises(oh.OutseeApiError, match="слишком мал"):
            await oh.ensure_public_image_url("https://cdn.example.com/a.png", force_rehost=True)
