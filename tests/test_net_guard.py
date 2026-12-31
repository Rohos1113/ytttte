"""Общий SSRF-guard: проверка IP/DNS и ручная обработка редиректов."""

from __future__ import annotations

import socket

import httpx
import pytest

from app.services import net_guard
from app.services.net_guard import (
    PublicFetchError,
    UnsafeUrl,
    fetch_public_bytes,
    validate_public_http_url,
    validate_public_url_sync,
)


def _fake_getaddrinfo(ip: str):
    def _res(host, port, *args, **kwargs):
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port or 443))]

    return _res


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[2002:7f00:1::]/",
        "http://[64:ff9b::7f00:1]/",
        "http://localhost/",
        "http://metadata.google.internal/",
        "http://printer.local/",
        "http://x.internal/",
        "http://user:pass@8.8.8.8/",
        "file:///C:/Windows/win.ini",
        "ftp://8.8.8.8/x",
        "http://",
    ],
)
def test_validate_rejects_non_public_and_bad_urls(url: str) -> None:
    with pytest.raises(UnsafeUrl):
        validate_public_url_sync(url, resolve_dns=False)


@pytest.mark.parametrize(
    "url",
    ["https://8.8.8.8/a.png", "http://1.1.1.1/a.png", "https://[2606:4700:4700::1111]/a.png"],
)
def test_validate_accepts_public_literals(url: str) -> None:
    assert validate_public_url_sync(url, resolve_dns=False) == url


def test_validate_dns_private_and_mixed_answers(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("10.0.0.7"))
    with pytest.raises(UnsafeUrl, match="непубличный"):
        validate_public_url_sync("https://internal.example/a.png")

    def mixed(host, port, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]

    monkeypatch.setattr(net_guard.socket, "getaddrinfo", mixed)
    with pytest.raises(UnsafeUrl, match="непубличный"):
        validate_public_url_sync("https://mixed.example/a.png")


def test_validate_dns_failure_is_fail_closed(monkeypatch) -> None:
    def boom(*_a, **_k):
        raise OSError("DNS down")

    monkeypatch.setattr(net_guard.socket, "getaddrinfo", boom)
    with pytest.raises(UnsafeUrl, match="DNS"):
        validate_public_url_sync("https://nodns.example/a.png")


def test_numeric_host_is_resolved_even_without_dns_mode(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("127.0.0.1"))
    for url in [
        "http://0x7f000001/",
        "http://2130706433/",
        "http://0177.0.0.1/",
    ]:
        with pytest.raises(UnsafeUrl, match="непубличный|не удалось|не вернул"):
            validate_public_url_sync(url, resolve_dns=False)


@pytest.mark.asyncio
async def test_async_validate_rejects_private_dns(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("192.168.5.5"))
    with pytest.raises(UnsafeUrl):
        await validate_public_http_url("https://rebind.example/a.png")


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _patch_transport(monkeypatch, handler):
    requests: list[str] = []

    def wrapped_handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return handler(request)

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(wrapped_handler)
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr(net_guard.httpx, "AsyncClient", factory)
    return requests


@pytest.mark.asyncio
async def test_fetch_blocks_redirect_to_private_without_following(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("93.184.216.34"))

    def handler(req: httpx.Request) -> httpx.Response:
        if str(req.url) == "https://pub.example/start":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest"})
        return httpx.Response(200, content=b"should-not-be-fetched")

    requests = _patch_transport(monkeypatch, handler)
    with pytest.raises(UnsafeUrl, match="публичным"):
        await fetch_public_bytes("https://pub.example/start", max_bytes=1024)
    assert requests == ["https://pub.example/start"]


@pytest.mark.asyncio
async def test_fetch_blocks_protocol_relative_redirect(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("93.184.216.34"))

    def handler(req: httpx.Request) -> httpx.Response:
        if str(req.url) == "https://pub.example/start":
            return httpx.Response(302, headers={"Location": "//127.0.0.1/secret"})
        return httpx.Response(200, content=b"x")

    requests = _patch_transport(monkeypatch, handler)
    with pytest.raises(UnsafeUrl):
        await fetch_public_bytes("https://pub.example/start", max_bytes=1024)
    assert requests == ["https://pub.example/start"]


@pytest.mark.asyncio
async def test_fetch_follows_public_redirect_chain(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("93.184.216.34"))

    def handler(req: httpx.Request) -> httpx.Response:
        if str(req.url) == "https://pub.example/start":
            return httpx.Response(301, headers={"Location": "https://cdn.example/final.png"})
        return httpx.Response(200, content=b"payload", headers={"Content-Type": "image/png; charset=x"})

    requests = _patch_transport(monkeypatch, handler)
    data, final_url, ctype = await fetch_public_bytes("https://pub.example/start", max_bytes=1024)
    assert data == b"payload"
    assert final_url == "https://cdn.example/final.png"
    assert ctype == "image/png"
    assert requests == ["https://pub.example/start", "https://cdn.example/final.png"]


@pytest.mark.asyncio
async def test_fetch_enforces_size_limit_and_http_errors(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("93.184.216.34"))

    def big(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 11)

    _patch_transport(monkeypatch, big)
    with pytest.raises(PublicFetchError, match="больше лимита"):
        await fetch_public_bytes("https://pub.example/big", max_bytes=10)

    def err(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    _patch_transport(monkeypatch, err)
    with pytest.raises(PublicFetchError, match="HTTP 404"):
        await fetch_public_bytes("https://pub.example/missing", max_bytes=10)


@pytest.mark.asyncio
async def test_fetch_rejects_missing_location_and_too_many_redirects(monkeypatch) -> None:
    monkeypatch.setattr(net_guard.socket, "getaddrinfo", _fake_getaddrinfo("93.184.216.34"))

    def no_loc(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302)

    _patch_transport(monkeypatch, no_loc)
    with pytest.raises(PublicFetchError, match="без Location"):
        await fetch_public_bytes("https://pub.example/start", max_bytes=10)

    def loop(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/next"})

    _patch_transport(monkeypatch, loop)
    with pytest.raises(PublicFetchError, match="слишком много редиректов"):
        await fetch_public_bytes("https://pub.example/start", max_bytes=10, max_redirects=2)
